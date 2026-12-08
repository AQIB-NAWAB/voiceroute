import type { Metadata } from "next";
import { JetBrains_Mono, Plus_Jakarta_Sans } from "next/font/google";
import { TopNav } from "@/components/TopNav";
import "./globals.css";

const sans = Plus_Jakarta_Sans({
  subsets: ["latin"],
  variable: "--font-sans",
  display: "swap",
});

const mono = JetBrains_Mono({
  subsets: ["latin"],
  variable: "--font-mono",
  display: "swap",
});

export const metadata: Metadata = {
  title: "VoiceRoute — Live AI Phone Receptionist & Speed/Cost Debugger",
  description:
    "Test a live self-hosted LiveKit + SIP AI phone agent. Measure real response speed, test mid-sentence interruptions, warm transfers, and compare call costs against Vapi and Retell.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" className={`${sans.variable} ${mono.variable}`}>
      <body className="min-h-screen bg-[#fafaf9] font-sans text-zinc-900 antialiased">
        <TopNav />
        <main className="mx-auto max-w-6xl px-5 py-4">{children}</main>
      </body>
    </html>
  );
}
