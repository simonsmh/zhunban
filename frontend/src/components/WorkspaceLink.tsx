"use client";

import type { ComponentProps } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { isMarketPath } from "@/lib/marketPaths";

type Props = Omit<ComponentProps<typeof Link>, "href" | "onNavigate"> & { href: string };

// Next synchronizes usePathname and useSearchParams with the native History API.
// onNavigate preserves normal links for modified clicks, new tabs and downloads.
export default function WorkspaceLink({ href, prefetch, ...props }: Props) {
  const path = usePathname();
  const local = isMarketPath(path) && isMarketPath(href.split(/[?#]/, 1)[0]);
  return <Link {...props} href={href} prefetch={local ? false : prefetch ?? false}
    onNavigate={local ? event => {
      event.preventDefault();
      if (location.pathname + location.search + location.hash !== href) {
        window.history.pushState(null, "", href);
      }
    } : undefined} />;
}
