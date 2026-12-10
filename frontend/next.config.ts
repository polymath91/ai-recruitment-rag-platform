import type { NextConfig } from "next";

const apiOrigin = process.env.HIREPILOT_API_ORIGIN ?? "http://127.0.0.1:8000";
if (!/^http:\/\/(?:127\.0\.0\.1|localhost):[0-9]{1,5}$/.test(apiOrigin)
    || Number(apiOrigin.split(":").at(-1)) > 65535 || Number(apiOrigin.split(":").at(-1)) === 0) {
  throw new Error("HIREPILOT_API_ORIGIN must point to a local HTTP port.");
}

const config: NextConfig = {
  agentRules: false,
  devIndicators: false,
  experimental: { agentUpgrade: false },
  async rewrites() {
    return [{ source: "/api/:path*", destination: apiOrigin + "/api/:path*" }];
  },
};

export default config;
