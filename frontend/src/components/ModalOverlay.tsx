"use client";

import type { ReactNode } from "react";
import { createPortal } from "react-dom";

export function ModalOverlay({ children }: { children: ReactNode }) {
  if (typeof document === "undefined") return null;

  // Keep fixed positioning relative to the viewport, outside the animated page.
  return createPortal(
    <div className="fixed inset-0 z-50 flex items-end justify-center bg-slate-900/45 backdrop-blur-sm sm:items-center sm:p-4">
      {children}
    </div>,
    document.body,
  );
}
