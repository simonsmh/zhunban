"use client";

import { useEffect, type ReactNode, type RefObject } from "react";
import { X } from "lucide-react";
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";

/** Render the very same links on wide screens and inside the small-screen focus boundary. */
export function SmallScreenNav({ open, setOpen, trigger, children }: {
  open: boolean; setOpen: (value: boolean) => void;
  trigger: RefObject<HTMLButtonElement | null>; children: ReactNode;
}) {
  useEffect(() => {
    if (!open) return;
    const desktop = window.matchMedia("(min-width: 961px)");
    const resize = () => { if (desktop.matches) setOpen(false); };
    desktop.addEventListener("change", resize);
    return () => desktop.removeEventListener("change", resize);
  }, [open, setOpen]);
  if (!open) return children;
  return <Dialog open={open} onOpenChange={setOpen}>
    <DialogContent centered={false} className="phone-navigation" finalFocus={trigger} showCloseButton={false}>
      <DialogTitle className="sr-only">全部功能</DialogTitle>
      <DialogDescription className="sr-only">选择需要打开的页面</DialogDescription>
      <DialogClose aria-label="收起导航" render={<Button size="icon-lg" variant="ghost" />}><X /></DialogClose>
      {children}
    </DialogContent>
  </Dialog>;
}
