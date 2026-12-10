import type { Metadata } from "next";
import { GeistSans } from "geist/font/sans";
import { Shell } from "./shell";
import "./globals.css";

export const metadata: Metadata = {
  title: "HirePilot AI",
  description: "Your local workspace for jobs, candidate matching, and applications.",
  robots: { index: false, follow: false },
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="en" className={GeistSans.variable}><body><Shell>{children}</Shell></body></html>;
}
