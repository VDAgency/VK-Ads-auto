import Image from "next/image";

import { SPECIALIST_NAME } from "@/lib/site";

/** Портрет специалиста. Файл прислала она сама для сайта, кадр обрезан по плечи. */
export function SpecialistPhoto() {
  return (
    <Image
      className="lp-person__photo"
      src="/anastasia-zhuk.webp"
      alt={`${SPECIALIST_NAME}, таргетолог`}
      width={720}
      height={900}
    />
  );
}
