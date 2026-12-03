import {
  Activity,
  BookOpen,
  History as HistoryIcon,
  LayoutDashboard,
  Menu,
  Settings as SettingsIcon,
  Server,
  X,
  Zap,
} from "lucide-react";
import { useEffect, useState } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { api, setToken } from "./api";
import { setAppTimezone } from "./time";
import { VersionFooter } from "./components/VersionFooter";
import type { AppSettings } from "./types";

const links = [
  { to: "/", label: "Dashboard", icon: LayoutDashboard, end: true },
  { to: "/playbooks", label: "Playbooks", icon: BookOpen },
  { to: "/inventory", label: "Inventory", icon: Server },
  { to: "/history", label: "History", icon: HistoryIcon },
  { to: "/settings", label: "Settings", icon: SettingsIcon },
];

function NavItems({ onNavigate }: { onNavigate?: () => void }) {
  return (
    <nav className="space-y-1">
      {links.map((l) => (
        <NavLink
          key={l.to}
          to={l.to}
          end={l.end}
          onClick={onNavigate}
          className={({ isActive }) =>
            `flex items-center gap-3 px-3 min-h-11 rounded-xl text-sm ${
              isActive ? "bg-mint/10 text-mint" : "text-slate-400 hover:bg-white/5 hover:text-slate-100"
            }`
          }
        >
          <l.icon size={16} />
          {l.label}
        </NavLink>
      ))}
    </nav>
  );
}

function SidebarChrome({
  onNavigate,
  onSignOut,
}: {
  onNavigate?: () => void;
  onSignOut: () => void;
}) {
  return (
    <>
      <div className="flex items-center gap-2 px-2 mb-8">
        <div className="h-9 w-9 rounded-xl bg-mint/15 text-mint grid place-items-center shrink-0">
          <Zap size={18} />
        </div>
        <div className="min-w-0">
          <div className="font-semibold tracking-wide">BLACKSTART</div>
          <div className="text-[10px] uppercase tracking-[0.2em] text-slate-500">Power orchestrator</div>
        </div>
      </div>
      <NavItems onNavigate={onNavigate} />
      <div className="mt-auto px-2 text-[11px] text-slate-500 space-y-3 pt-6">
        <div className="flex items-center gap-2">
          <Activity size={12} className="text-mint shrink-0" />
          Engine watching UPS
        </div>
        <button className="min-h-11 text-left text-slate-500 hover:text-slate-200" onClick={onSignOut}>
          Sign out
        </button>
        <VersionFooter />
      </div>
    </>
  );
}

export function Layout() {
  const navigate = useNavigate();
  const location = useLocation();
  const [menuOpen, setMenuOpen] = useState(false);

  useEffect(() => {
    api
      .get<AppSettings>("/api/settings")
      .then((s) => setAppTimezone(s.timezone || ""))
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    setMenuOpen(false);
  }, [location.pathname]);

  useEffect(() => {
    if (!menuOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setMenuOpen(false);
    };
    window.addEventListener("keydown", onKey);
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      window.removeEventListener("keydown", onKey);
      document.body.style.overflow = prev;
    };
  }, [menuOpen]);

  function signOut() {
    setToken(null);
    navigate("/login");
  }

  const pageTitle = links.find((l) => (l.end ? location.pathname === l.to : location.pathname.startsWith(l.to)))?.label
    ?? "Blackstart";

  return (
    <div className="min-h-screen md:grid md:grid-cols-[240px_1fr]">
      {/* Desktop sidebar */}
      <aside className="hidden md:flex border-r border-white/5 bg-ink-900/70 backdrop-blur px-4 py-6 flex-col">
        <SidebarChrome onSignOut={signOut} />
      </aside>

      {/* Mobile top bar */}
      <header className="md:hidden sticky top-0 z-40 flex items-center gap-3 border-b border-white/5 bg-ink-950/90 backdrop-blur px-3 py-2.5">
        <button
          type="button"
          className="min-h-11 min-w-11 grid place-items-center rounded-xl text-slate-200 hover:bg-white/5"
          aria-label="Open menu"
          aria-expanded={menuOpen}
          onClick={() => setMenuOpen(true)}
        >
          <Menu size={20} />
        </button>
        <div className="flex items-center gap-2 min-w-0">
          <div className="h-8 w-8 rounded-xl bg-mint/15 text-mint grid place-items-center shrink-0">
            <Zap size={16} />
          </div>
          <div className="min-w-0">
            <div className="text-sm font-semibold tracking-wide truncate">BLACKSTART</div>
            <div className="text-[10px] uppercase tracking-[0.16em] text-slate-500 truncate">{pageTitle}</div>
          </div>
        </div>
      </header>

      {/* Mobile drawer */}
      {menuOpen && (
        <div className="md:hidden fixed inset-0 z-50 flex">
          <button
            type="button"
            className="absolute inset-0 bg-black/60"
            aria-label="Close menu"
            onClick={() => setMenuOpen(false)}
          />
          <aside className="relative z-10 flex h-full w-[min(18rem,88vw)] flex-col border-r border-white/5 bg-ink-900 px-4 py-6 shadow-2xl">
            <button
              type="button"
              className="absolute right-3 top-3 min-h-11 min-w-11 grid place-items-center rounded-xl text-slate-400 hover:bg-white/5 hover:text-slate-100"
              aria-label="Close menu"
              onClick={() => setMenuOpen(false)}
            >
              <X size={18} />
            </button>
            <SidebarChrome onNavigate={() => setMenuOpen(false)} onSignOut={signOut} />
          </aside>
        </div>
      )}

      <main className="min-w-0 pb-[max(0.5rem,env(safe-area-inset-bottom))]">
        <Outlet />
      </main>
    </div>
  );
}
