"use client";

import { useEffect, useState } from "react";

import { apiFetch } from "@/lib/api";

type SiteReview = { title: string; video_url: string; poster_url: string | null };

/**
 * Ролики с сервера: список приходит из ядра, поэтому новый ролик виден без
 * пересборки. Само видео не грузится, пока человек не нажал «играть».
 * Роликов нет или список не пришёл: блока нет, ссылка на канал стоит рядом.
 */
export function ReviewVideos() {
  const [reviews, setReviews] = useState<SiteReview[]>([]);

  useEffect(() => {
    let active = true;
    apiFetch<SiteReview[]>("/site/reviews").then(
      (list) => {
        if (active) setReviews(list);
      },
      () => undefined,
    );
    return () => {
      active = false;
    };
  }, []);

  if (reviews.length === 0) return null;

  return (
    <ul className="st-videos">
      {reviews.map((review) => (
        <li key={review.video_url}>
          <figure>
            <video
              src={review.video_url}
              poster={review.poster_url ?? undefined}
              preload="none"
              controls
              playsInline
              aria-label={review.title}
            />
            <figcaption>{review.title}</figcaption>
          </figure>
        </li>
      ))}
    </ul>
  );
}
