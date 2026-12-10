"use client";

import {
  ArrowUpRightIcon, BriefcaseIcon, CompassIcon, HouseIcon,
  GearSixIcon, ListChecksIcon, ListIcon, SidebarSimpleIcon, UserCircleIcon, XIcon,
} from "@phosphor-icons/react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { type ReactNode, useEffect, useRef, useState } from "react";

const primary = [
  { href: "/", label: "Home", icon: HouseIcon },
  { href: "/profile", label: "My Profile", icon: UserCircleIcon },
  { href: "/jobs", label: "Find Jobs", icon: BriefcaseIcon },
  { href: "/applications", label: "Applications", icon: ListChecksIcon },
  { href: "/settings", label: "Settings", icon: GearSixIcon },
];

export function Shell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const [collapsed, setCollapsed] = useState(false);
  const menu = useRef<HTMLDialogElement>(null);
  const mobileButton = useRef<HTMLButtonElement>(null);
  const [mobileOpen, setMobileOpen] = useState(false);
  const current = primary.find((item) => item.href === "/" ? pathname === "/" :
    pathname === item.href || pathname.startsWith(item.href + "/"));

  useEffect(() => {
    const desktop = window.matchMedia("(min-width: 768px)");
    const close = () => { if (desktop.matches) menu.current?.close(); };
    desktop.addEventListener("change", close);
    return () => desktop.removeEventListener("change", close);
  }, []);

  function navigation(mobile = false) {
    return <>
      <Link className="brand" href="/" aria-label="HirePilot AI home" onClick={() => { if (mobile) menu.current?.close(); }}>
        <span className="brand-icon"><CompassIcon size={22} weight="fill" /></span>
        <span className="brand-name title-3">HirePilot <span>AI</span></span>
      </Link>
      <nav aria-label={mobile ? "Mobile workspace" : "Workspace"}>
        <div className="nav-group"><p className="nav-caption caption-3">Workspace</p>
          {primary.map(({ href, label, icon: Icon }) => <Link className="nav-link title-4" title={label}
            aria-label={label} aria-current={current?.href === href ? "page" : undefined}
            key={href} href={href} onClick={() => { if (mobile) menu.current?.close(); }}>
            <Icon size={19} weight={current?.href === href ? "fill" : "regular"} />
            <span className="nav-label">{label}</span>
          </Link>)}
        </div>
      </nav>
      <div className="sidebar-footer caption-4"><span className="dot" /><span className="nav-label">Local workspace</span></div>
    </>;
  }

  return <div className={collapsed ? "app-shell collapsed" : "app-shell"}>
    <a href="#main" className="skip-link">Skip to content</a>
    <aside className="sidebar">{navigation()}</aside>
    <dialog ref={menu} id="mobile-navigation" className="mobile-menu" aria-label="Workspace navigation"
      onClose={() => { setMobileOpen(false); mobileButton.current?.focus(); }}>
      <button className="icon-button close-menu" aria-label="Close navigation" onClick={() => menu.current?.close()}><XIcon size={20} /></button>
      {navigation(true)}
    </dialog>
    <div className="app-content">
      <div className="topbar">
        <button className="icon-button desktop-toggle" aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          aria-expanded={!collapsed} onClick={() => setCollapsed(!collapsed)}><SidebarSimpleIcon size={20} /></button>
        <button ref={mobileButton} className="icon-button mobile-toggle" aria-label="Open navigation" aria-controls="mobile-navigation"
          aria-expanded={mobileOpen} onClick={() => { menu.current?.showModal(); setMobileOpen(true); }}><ListIcon size={22} /></button>
        <div className="breadcrumb caption-2"><span>Workspace</span><span aria-hidden="true">/</span><span>{current?.label ?? "HirePilot"}</span></div>
        <Link className="top-link button-sm" href="/jobs/new">Add job <ArrowUpRightIcon size={15} /></Link>
      </div>
      <main id="main" className="main" tabIndex={-1}>{children}</main>
    </div>
  </div>;
}
