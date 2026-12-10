import base64
import json
import logging
import os
import re
import secrets
import time
from datetime import timedelta
from email.utils import parseaddr
from hashlib import sha256
from hmac import compare_digest
from threading import Lock
from urllib.parse import urlencode

import httpx
from cryptography.fernet import Fernet, InvalidToken
from email_validator import EmailNotValidError, validate_email
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import utc_now
from ..discovery.platforms import platform_for_host
from ..vault.service import begin_vault_write
from .models import GmailGrant


AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
REVOKE = "https://oauth2.googleapis.com/revoke"
USERINFO = "https://openidconnect.googleapis.com/v1/userinfo"
MAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
SCOPES = {"send": "https://www.googleapis.com/auth/gmail.send", "read": "https://www.googleapis.com/auth/gmail.readonly"}
ROUTE = "/api/application-center/gmail"
GOOGLE_ID = re.compile(r"[\w-]{1,128}", re.ASCII)
STATE = re.compile(r"[A-Za-z0-9_-]{32,100}")


class GmailError(ValueError):
    pass


class DeliveryError(GmailError):
    def __init__(self, message, *, uncertain=False):
        super().__init__(message)
        self.uncertain = uncertain


class CallbackRedaction(logging.Filter):
    def filter(self, record):
        args = record.args
        if isinstance(args, tuple) and len(args) == 5 and str(args[2]).startswith(ROUTE + "/callback"):
            record.args = (*args[:2], ROUTE + "/callback", *args[3:])
        return True


def install_log_redaction():
    logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(item, CallbackRedaction) for item in logger.filters):
        logger.addFilter(CallbackRedaction())


class GmailService:
    def __init__(self, engine, client_factory=None):
        self.engine = engine
        self.client_factory = client_factory or self.default_client
        self.pending = {}
        self.lock = Lock()

    @staticmethod
    def default_client():
        return httpx.Client(timeout=httpx.Timeout(18, connect=5), trust_env=False, follow_redirects=False)

    def config(self):
        client_id = os.getenv("HIREPILOT_GMAIL_CLIENT_ID")
        secret = os.getenv("HIREPILOT_GMAIL_CLIENT_SECRET")
        key = os.getenv("HIREPILOT_GMAIL_TOKEN_KEY")
        try:
            if not (client_id and secret and key):
                raise ValueError
            port = int(os.getenv("HIREPILOT_GMAIL_PORT", "8000"))
            ui_port = int(os.getenv("HIREPILOT_GMAIL_UI_PORT", "3000"))
            if not (1 <= port <= 65535 and 1 <= ui_port <= 65535):
                raise ValueError
            cipher = Fernet(key.encode("ascii"))
        except (ValueError, TypeError, UnicodeError) as error:
            raise GmailError("Configure the Gmail Desktop OAuth credentials and encryption key in the backend environment.") from error
        return client_id, secret, cipher, port, ui_port

    def redirect_uri(self):
        return f"http://127.0.0.1:{self.config()[3]}" + ROUTE + "/callback"

    def settings_url(self, result):
        try:
            port = self.config()[4]
        except GmailError:
            port = 3000
        return f"http://127.0.0.1:{port}/settings?gmail={result}"

    def status(self, db):
        try:
            port = self.config()[3]
        except GmailError:
            return {"configured": False, "grants": {}, "connect": {}}
        return {
            "configured": True, "grants": {g.permission: {"account": g.account, "expires_at": g.expires_at}
                                           for g in db.scalars(select(GmailGrant))},
            "connect": {key: f"http://127.0.0.1:{port}{ROUTE}/connect?permission={key}" for key in SCOPES},
        }

    def begin(self, permission):
        client_id = self.config()[0]
        state, verifier = secrets.token_urlsafe(38), secrets.token_urlsafe(48)
        expires = time.monotonic() + 600
        challenge = base64.urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("=")
        with self.lock:
            self.pending = {key: value for key, value in self.pending.items() if value[2] > time.monotonic()}
            if len(self.pending) >= 32:
                del self.pending[next(iter(self.pending))]
            self.pending[state] = (permission, verifier, expires)
        url = AUTH + "?" + urlencode({
            "client_id": client_id, "redirect_uri": self.redirect_uri(), "response_type": "code",
            "scope": "openid email " + SCOPES[permission], "state": state, "code_challenge": challenge,
            "code_challenge_method": "S256", "access_type": "offline", "prompt": "consent select_account",
        })
        return url, state

    @staticmethod
    def token_data(response):
        if response.status_code != 200:
            raise GmailError("Google did not authorize the token. Reconnect Gmail and try again.")
        try:
            value = response.json()
            expires = int(value.get("expires_in", 0))
            access = value.get("access_token")
            if not isinstance(access, str) or not access or not 1 <= expires <= 86400:
                raise ValueError
            return value, utc_now() + timedelta(seconds=expires)
        except (ValueError, TypeError, AttributeError) as error:
            raise GmailError("Google returned an invalid token response.") from error

    def complete(self, state, cookie, code, denied=False):
        if not state or not cookie or not STATE.fullmatch(state) or not compare_digest(state, cookie):
            raise GmailError("Gmail authorization state did not match this browser.")
        with self.lock:
            pending = self.pending.pop(state, None)
        if pending is None or pending[2] <= time.monotonic() or denied or not code:
            raise GmailError("Gmail authorization expired or was declined.")
        permission, verifier, _ = pending
        client_id, secret, cipher, *_ = self.config()
        try:
            with self.client_factory() as client:
                response = client.post(TOKEN, data={"client_id": client_id, "client_secret": secret, "code": code,
                    "code_verifier": verifier, "redirect_uri": self.redirect_uri(), "grant_type": "authorization_code"})
                tokens, expires = self.token_data(response)
                scope = tokens.get("scope", "")
                if not isinstance(scope, str) or SCOPES[permission] not in scope.split():
                    raise GmailError("The requested Gmail permission was not granted.")
                identity = client.get(USERINFO, headers={"Authorization": "Bearer " + tokens["access_token"]})
                identity.raise_for_status()
                user = identity.json()
                if user.get("email_verified") is not True:
                    raise GmailError("Google did not verify the account email address.")
                account = validate_email(user.get("email", ""), check_deliverability=False).normalized
        except (httpx.HTTPError, EmailNotValidError, TypeError, AttributeError) as error:
            raise GmailError("Could not verify the Google account.") from error
        except json.JSONDecodeError as error:
            raise GmailError("Google returned an invalid account response.") from error

        with self.lock, Session(self.engine) as db:
            begin_vault_write(db)
            grants = list(db.scalars(select(GmailGrant)))
            if any(grant.account.casefold() != account.casefold() for grant in grants):
                raise GmailError("Disconnect the existing Gmail account before connecting a different account.")
            grant = db.get(GmailGrant, permission)
            stored = self.unseal(cipher, grant) if grant and not tokens.get("refresh_token") else {}
            refresh = tokens.get("refresh_token") or stored.get("refresh")
            if not isinstance(refresh, str) or not refresh:
                raise GmailError("Google did not provide offline access. Reconnect and grant consent.")
            if grant is None:
                grant = GmailGrant(permission=permission)
                db.add(grant)
            grant.account, grant.expires_at = account, expires
            grant.sealed_tokens = cipher.encrypt(json.dumps({"access": tokens["access_token"], "refresh": refresh}).encode())
            db.commit()

    @staticmethod
    def unseal(cipher, grant):
        try:
            return json.loads(cipher.decrypt(grant.sealed_tokens))
        except (InvalidToken, ValueError, TypeError) as error:
            raise GmailError("The Gmail token encryption key does not match. Disconnect, then reconnect Gmail.") from error

    def access(self, permission):
        client_id, secret, cipher, *_ = self.config()
        with self.lock, Session(self.engine) as db:
            grant = db.get(GmailGrant, permission)
            if not grant:
                raise GmailError("Connect Gmail " + ("sending" if permission == "send" else "reply reading") + " first.")
            data = self.unseal(cipher, grant)
            if grant.expires_at > utc_now() + timedelta(seconds=60):
                return data["access"], grant.account
            try:
                with self.client_factory() as client:
                    refreshed = client.post(TOKEN, data={"client_id": client_id, "client_secret": secret,
                        "refresh_token": data["refresh"], "grant_type": "refresh_token"})
                updated, expires = self.token_data(refreshed)
            except httpx.HTTPError as error:
                raise GmailError("Could not refresh Gmail access. Check the connection and retry.") from error
            grant.sealed_tokens = cipher.encrypt(json.dumps(
                {"access": updated["access_token"], "refresh": updated.get("refresh_token") or data["refresh"]}
            ).encode())
            grant.expires_at = expires
            account = grant.account
            db.commit()
            return updated["access_token"], account

    def disconnect(self):
        tokens = set()
        with self.lock, Session(self.engine) as db:
            grants = list(db.scalars(select(GmailGrant)))
            try:
                cipher = self.config()[2]
                for grant in grants:
                    tokens.add(self.unseal(cipher, grant)["refresh"])
            except GmailError:
                pass
            for grant in grants:
                db.delete(grant)
            db.commit()
        revoked = bool(tokens) or not grants
        for token in tokens:
            try:
                with self.client_factory() as client:
                    response = client.post(REVOKE, data={"token": token})
                    revoked = revoked and response.status_code == 200
            except httpx.HTTPError:
                revoked = False
        return revoked

    def send(self, token, message):
        try:
            with self.client_factory() as client:
                response = client.post(MAIL + "/messages/send", headers={"Authorization": "Bearer " + token},
                                       json={"raw": base64.urlsafe_b64encode(message).decode()})
        except httpx.HTTPError as error:
            raise DeliveryError("Connection ended before Gmail confirmed delivery.", uncertain=True) from error
        if response.status_code < 200 or response.status_code >= 300:
            uncertain = not (400 <= response.status_code < 500 and response.status_code != 408)
            detail = f"Gmail returned HTTP {response.status_code}." if not uncertain else "Gmail did not confirm delivery."
            raise DeliveryError(detail, uncertain=uncertain)
        try:
            body = response.json()
            message_id = body["id"]
            if not GOOGLE_ID.fullmatch(message_id):
                raise ValueError
            thread_id = body.get("threadId")
            return message_id, thread_id if isinstance(thread_id, str) and GOOGLE_ID.fullmatch(thread_id) else None
        except (ValueError, KeyError, TypeError) as error:
            raise DeliveryError("Gmail accepted the request without a usable message confirmation.", uncertain=True) from error

    def thread(self, token, thread_id):
        if not GOOGLE_ID.fullmatch(thread_id):
            raise GmailError("The saved Gmail thread ID is invalid.")
        try:
            with self.client_factory() as client:
                response = client.get(MAIL + "/threads/" + thread_id,
                    headers={"Authorization": "Bearer " + token},
                    params={"format": "full", "fields": "id,messages(id,threadId,internalDate,labelIds,snippet,payload(headers))"})
                response.raise_for_status()
            result = response.json()
            if result.get("id") != thread_id or not isinstance(result.get("messages"), list):
                raise ValueError
            return result["messages"]
        except (httpx.HTTPError, ValueError, TypeError, AttributeError) as error:
            raise GmailError("Could not read the saved Gmail thread.") from error

    def job_alerts(self):
        token, _ = self.access("read")
        headers = {"Authorization": "Bearer " + token}
        deadline = time.monotonic() + 25
        alerts = []
        try:
            with self.client_factory() as client:
                result = client.get(MAIL + "/messages", headers=headers, params={
                    "q": "label:HirePilot-Job-Alerts newer_than:30d -in:spam -in:trash",
                    "maxResults": 8, "fields": "messages(id),nextPageToken",
                }).raise_for_status().json()
                messages = result.get("messages", [])
                if not isinstance(messages, list):
                    raise ValueError
                for row in messages[:8]:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return alerts, True
                    message_id = row.get("id", "")
                    if not GOOGLE_ID.fullmatch(message_id):
                        continue
                    message = client.get(MAIL + "/messages/" + message_id, headers=headers,
                        timeout=min(remaining, 8), params={"format": "metadata",
                            "metadataHeaders": ["Subject", "From"], "fields": "id,snippet,payload(headers)"})
                    if message.status_code == 404:
                        continue
                    data = message.raise_for_status().json()
                    if data.get("id") != message_id:
                        continue
                    metadata = {item.get("name", "").casefold(): str(item.get("value", ""))
                                for item in data.get("payload", {}).get("headers", [])}
                    sender = parseaddr(metadata.get("from", ""))[1]
                    alert = {"id": message_id, "subject": metadata.get("subject", "")[:250],
                             "snippet": str(data.get("snippet") or "")[:500]}
                    if platform := platform_for_host(sender.rpartition("@")[2]):
                        alert["platform"] = platform
                    alerts.append(alert)
                return alerts, bool(result.get("nextPageToken")) or len(messages) > 8
        except (httpx.HTTPError, ValueError, TypeError, AttributeError) as error:
            raise GmailError("Could not read the labeled Gmail job alerts.") from error
