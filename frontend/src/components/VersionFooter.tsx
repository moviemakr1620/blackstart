import { useEffect, useState } from "react";

type VersionInfo = {
  version: string;
  commit: string;
  build_date?: string;
  source?: string;
  update_available?: boolean;
  latest_commit?: string;
};

export function VersionFooter({ className = "" }: { className?: string }) {
  const [info, setInfo] = useState<VersionInfo | null>(null);
  useEffect(() => {
    fetch("/api/version")
      .then((r) => (r.ok ? r.json() : null))
      .then((body) => body && setInfo(body))
      .catch(() => undefined);
  }, []);
  if (!info) return null;
  return (
    <div className={`text-[10px] leading-4 text-slate-500 ${className}`}>
      <div className="mono">v{info.version}</div>
      {info.update_available && (
        <a
          href="https://github.com/moviemakr1620/blackstart#updates"
          className="text-amber hover:underline"
          title="A newer commit is on GitHub"
        >
          Update available
        </a>
      )}
    </div>
  );
}
