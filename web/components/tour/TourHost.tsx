"use client";

import { useEffect, useState } from "react";

import { markTourSeen } from "@/lib/api";

import type { Tours } from "./hints";
import { Tour } from "./Tour";
import { TOUR_EVENT, type TourKind } from "./TourButtons";

import "./tour.css";

const KEY = "overview";
const POLL_MS = 250;
/** Данные так и не пришли: показ по просьбе всё равно начинаем. */
const PATIENCE = 20;
/** Пока на экране есть хоть что-то из этого, показывать рано. */
const BUSY = '.adm-skel, .cab-skeleton, .adm-error, .cab-problem, [role="dialog"], dialog[open]';

// Если ядро не сохранило просмотр, в этой вкладке он всё равно не повторяется.
const finished = new Set<string>();
function remember(key: string) {
  finished.add(key);
  try {
    sessionStorage.setItem(key, "1");
  } catch {
    // Хранилище закрыто: хватит памяти страницы.
  }
}
function remembered(key: string): boolean {
  try {
    return finished.has(key) || sessionStorage.getItem(key) !== null;
  } catch {
    return finished.has(key);
  }
}

/** Решает, когда показывать подсказки: сами при первом входе, по «?» и по просьбе. */
export function TourHost({
  tours,
  screen,
  home,
  scope,
  userId,
  seen,
  token = null,
  helpHref,
}: {
  tours: Tours;
  screen: string;
  /** Экран, с которого идёт общий показ, и его адрес. */
  home: { screen: string; hash: string };
  scope: "admin" | "cabinet";
  userId: number;
  seen: string[];
  token?: string | null;
  helpHref?: string;
}) {
  const [open, setOpen] = useState<TourKind | null>(null);
  const [asked, setAsked] = useState(false);
  const memory = `tour:${scope}:${userId}`;
  const known = seen.includes(KEY);
  const atHome = screen === home.screen;

  useEffect(() => {
    const onStart = (event: Event) => {
      if ((event as CustomEvent<TourKind>).detail === "screen") {
        setOpen("screen");
        return;
      }
      location.hash = home.hash;
      setAsked(true);
    };
    window.addEventListener(TOUR_EVENT, onStart);
    return () => window.removeEventListener(TOUR_EVENT, onStart);
  }, [home.hash]);

  useEffect(() => {
    if (known) return;
    // В прошлый раз просмотр не сохранился: молча пробуем ещё раз.
    if (remembered(memory)) markTourSeen(scope, KEY, token).catch(() => undefined);
  }, [known, memory, scope, token]);

  useEffect(() => {
    if (open || !atHome) return;
    if (!asked && (known || remembered(memory))) return;
    let ticks = 0;
    const timer = setInterval(() => {
      ticks += 1;
      if (document.querySelector(BUSY) && !(asked && ticks > PATIENCE)) return;
      setAsked(false);
      setOpen("full");
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [open, atHome, asked, known, memory]);

  if (!open) return null;

  return (
    <Tour
      hints={open === "full" ? tours.full : (tours[screen] ?? [])}
      helpHref={open === "screen" ? helpHref : undefined}
      onClose={() => {
        setOpen(null);
        if (open !== "full" || known || remembered(memory)) return;
        remember(memory);
        markTourSeen(scope, KEY, token).catch(() => undefined);
      }}
    />
  );
}
