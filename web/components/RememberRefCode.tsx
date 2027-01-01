"use client";

import { useEffect } from "react";

import { rememberRefCode } from "@/lib/referral";

/** Запоминает `?ref=` на любой странице, куда привела реферальная ссылка. */
export function RememberRefCode() {
  useEffect(rememberRefCode, []);
  return null;
}
