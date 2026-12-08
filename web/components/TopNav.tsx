"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { Calculator, History, Phone, PhoneCall } from "lucide-react";

const NAV_ITEMS = [
  { href: "/", label: "Live Test Call", icon: Phone },
  { href: "/calls", label: "Past Calls", icon: History },
  { href: "/calculator", label: "Savings Calculator", icon: Calculator },
];

export function TopNav() {
  const pathname = usePathname();

  return (
    <header className="sticky top-0 z-40 border-b border-zinc-200 bg-white/90 backdrop-blur-md">
      <div className="mx-auto flex max-w-6xl items-center justify-between px-5 py-3.5">
        <Link href="/" className="flex items-center gap-2.5">
          <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-zinc-900 text-white">
            <PhoneCall className="h-4 w-4" />
          </span>
          <div className="leading-tight">
            <span className="text-sm font-bold tracking-tight text-zinc-900">VoiceRoute</span>
            <span className="ml-2 hidden rounded-full bg-zinc-100 px-2 py-0.5 text-[11px] font-medium text-zinc-600 sm:inline-block">
              Open-Source LiveKit + SIP
            </span>
          </div>
        </Link>

        <nav className="flex items-center gap-1">
          {NAV_ITEMS.map((item) => {
            const active = pathname === item.href;
            const Icon = item.icon;
            return (
              <Link
                key={item.href}
                href={item.href}
                className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm font-medium transition ${
                  active
                    ? "bg-zinc-900 text-white"
                    : "text-zinc-600 hover:bg-zinc-100 hover:text-zinc-900"
                }`}
              >
                <Icon className={`h-3.5 w-3.5 ${active ? "text-white" : "text-zinc-400"}`} />
                <span>{item.label}</span>
              </Link>
            );
          })}
        </nav>
      </div>
    </header>
  );
}
