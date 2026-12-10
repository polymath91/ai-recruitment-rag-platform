import { Empty, TextLink } from "./ui";

export default function NotFound() {
  return <section className="surface panel"><Empty icon={<span aria-hidden="true">?</span>}
    title="Page not found" text="This workspace page could not be found."
    action={<TextLink href="/">Back to dashboard</TextLink>} /></section>;
}
