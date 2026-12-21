"use client";

import { useEffect, useState } from "react";
import Image from "next/image";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { ExternalLink, Menu, Terminal, X } from "lucide-react";
import { GithubIcon } from "@/components/ui/icons";
import { cn } from "@/lib/utils";

const navLinks = [
  { href: "/#demo", label: "Demo" },
  { href: "/#why", label: "Why" },
  { href: "/#how", label: "How it Works" },
  { href: "/#privacy", label: "Security & Privacy" },
  { href: "/#mcp", label: "MCP Spec" },
  { href: "/developers", label: "Developers" },
];

export const Navbar = () => {
  const pathname = usePathname();
  const [scrolled, setScrolled] = useState(false);
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);

  useEffect(() => {
    const handleScroll = () => setScrolled(window.scrollY > 20);
    window.addEventListener("scroll", handleScroll, { passive: true });
    return () => window.removeEventListener("scroll", handleScroll);
  }, []);

  const closeMenu = () => setMobileMenuOpen(false);
  const links = navLinks.map(({ href, label }) => (
    <Link
      key={href}
      href={href}
      onClick={closeMenu}
      aria-current={href === pathname ? "page" : undefined}
      className={cn(
        "rounded-sm transition-colors hover:text-white focus-visible:outline-2 focus-visible:outline-blue-400",
        href === pathname || (href === "/#demo" && pathname === "/")
          ? "text-blue-300"
          : "text-zinc-400"
      )}
    >
      {label}
    </Link>
  ));

  const actions = (
    <>
      <a
        href="https://github.com/NavadeepDj/ContextPortal"
        target="_blank"
        rel="noreferrer"
        className="inline-flex h-8 items-center justify-center gap-2 rounded-md border border-zinc-800 bg-zinc-900/50 px-3 text-xs font-medium text-zinc-300 hover:bg-zinc-800 hover:text-white focus-visible:outline-2 focus-visible:outline-blue-400"
      >
        <span aria-hidden="true"><GithubIcon className="size-4" /></span>
        GitHub
        <ExternalLink className="size-3 text-zinc-500" aria-hidden="true" />
      </a>
      <Link
        href="/developers#install"
        onClick={closeMenu}
        className="inline-flex h-8 items-center justify-center gap-1.5 rounded-md bg-gradient-to-r from-blue-600 to-indigo-600 px-3 text-xs font-medium text-white shadow-lg shadow-blue-500/25 hover:brightness-110 focus-visible:outline-2 focus-visible:outline-blue-400"
      >
        <Terminal className="size-3.5" aria-hidden="true" />
        Install CLI
      </Link>
    </>
  );

  return (
    <header
      className={cn(
        "sticky top-0 z-50 w-full border-b backdrop-blur-md transition-all duration-300",
        scrolled ? "border-zinc-800/80 bg-zinc-950/75 shadow-sm shadow-black/40" : "border-transparent"
      )}
    >
      <div className="mx-auto flex h-16 max-w-7xl items-center justify-between px-4 sm:px-6 lg:px-8">
        <Link href="/" onClick={closeMenu} className="group flex items-center gap-2.5 rounded-md focus-visible:outline-2 focus-visible:outline-blue-400">
          <Image src="/logo.svg" width={36} height={36} alt="" className="rounded-lg shadow-md shadow-blue-500/20" />
          <span className="font-bold tracking-tight text-white transition-colors group-hover:text-blue-400">
            ContextPortal
          </span>
        </Link>

        <nav aria-label="Main navigation" className="hidden items-center gap-4 text-sm font-medium lg:flex xl:gap-7">
          {links}
        </nav>
        <div className="hidden items-center gap-3 lg:flex">{actions}</div>

        <button
          type="button"
          onClick={() => setMobileMenuOpen(!mobileMenuOpen)}
          className="rounded-lg p-2 text-zinc-300 hover:text-white focus-visible:outline-2 focus-visible:outline-blue-400 lg:hidden"
          aria-label="Toggle navigation"
          aria-expanded={mobileMenuOpen}
          aria-controls="mobile-navigation"
        >
          {mobileMenuOpen ? <X className="size-6" aria-hidden="true" /> : <Menu className="size-6" aria-hidden="true" />}
        </button>
      </div>

      {mobileMenuOpen && (
        <nav
          id="mobile-navigation"
          aria-label="Main navigation"
          className="flex flex-col gap-4 border-b border-zinc-800 bg-zinc-950/95 px-4 py-5 text-sm font-medium lg:hidden"
        >
          {links}
          <div className="flex flex-col gap-2 border-t border-zinc-800 pt-3">{actions}</div>
        </nav>
      )}
    </header>
  );
};
