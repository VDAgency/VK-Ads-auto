"use client";

import { useEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";

import type { ClientAnalytics, MetricKey } from "@/lib/api";

const HEIGHT = 220;
const EDGE = { top: 12, right: 12, bottom: 28 };
const ROWS = 4;

/** «2027-01-05» → «5 янв». Полдень, чтобы часовой пояс не сдвинул день. */
export function shortDay(iso: string): string {
  return new Date(`${iso}T12:00:00`)
    .toLocaleDateString("ru-RU", { day: "numeric", month: "short" })
    .replace(".", "");
}

/** Подпись оси: «800», «25 тыс», «1,5 млн». */
function tickText(value: number): string {
  if (value >= 1_000_000) return `${(value / 1_000_000).toLocaleString("ru-RU")} млн`;
  if (value >= 10_000) return `${(value / 1000).toLocaleString("ru-RU")} тыс`;
  return value.toLocaleString("ru-RU");
}

/** Верх шкалы: ближайшее круглое число, которое делится на линии сетки без дробей. */
function scaleTop(max: number): number {
  const step = Math.max(max, 1) / ROWS;
  const power = 10 ** Math.floor(Math.log10(step));
  const nice = [1, 2, 2.5, 5, 10].find((value) => value * power >= step) ?? 10;
  return Math.max(nice * power, 1) * ROWS;
}

/**
 * График по дням одного показателя. Дни без данных остаются разрывом, а не нулём.
 * Значение дня доступно наведением, касанием и стрелками с клавиатуры.
 */
export function DailyChart({
  points,
  metric,
  title,
  format,
}: {
  points: ClientAnalytics["points"];
  metric: MetricKey;
  title: string;
  format: (value: number) => string;
}) {
  const boxRef = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(600);
  const [picked, setPicked] = useState<number | null>(null);

  useEffect(() => {
    const box = boxRef.current;
    if (!box) return;
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(box);
    return () => observer.disconnect();
  }, []);

  const values = points.map((point) => point[metric]);
  const top = scaleTop(Math.max(0, ...values.filter((value) => value !== null)));
  const ticks = Array.from({ length: ROWS + 1 }, (_, row) => (top / ROWS) * row);
  // Поле слева под самую длинную подпись, иначе «100 тыс» обрезается.
  const longest = Math.max(...ticks.map((value) => tickText(value).length));
  const PAD = { ...EDGE, left: Math.max(44, longest * 7 + 14) };
  const plotWidth = Math.max(width - PAD.left - PAD.right, 1);
  const plotHeight = HEIGHT - PAD.top - PAD.bottom;
  const x = (index: number) =>
    PAD.left + (points.length > 1 ? (index / (points.length - 1)) * plotWidth : plotWidth / 2);
  const y = (value: number) => PAD.top + plotHeight * (1 - value / top);

  // Подряд идущие дни с данными: каждый кусок рисуется своей линией.
  const runs: number[][] = [];
  values.forEach((value, index) => {
    if (value === null) return;
    const last = runs.at(-1);
    if (last && last.at(-1) === index - 1) last.push(index);
    else runs.push([index]);
  });

  const labelEvery = Math.max(
    1,
    Math.ceil(points.length / Math.max(2, Math.floor(plotWidth / 72))),
  );
  // Период мог смениться, пока день был выбран.
  const active = picked !== null && picked < points.length ? picked : null;

  function pickByPointer(event: PointerEvent<HTMLDivElement>) {
    const left = event.clientX - event.currentTarget.getBoundingClientRect().left - PAD.left;
    const index = Math.round((left / plotWidth) * (points.length - 1));
    setPicked(Math.min(Math.max(index, 0), points.length - 1));
  }

  function pickByKey(event: KeyboardEvent<HTMLDivElement>) {
    const last = points.length - 1;
    const from = active ?? last;
    const next = {
      ArrowLeft: active === null ? last : Math.max(from - 1, 0),
      ArrowRight: active === null ? 0 : Math.min(from + 1, last),
      Home: 0,
      End: last,
    }[event.key];
    if (next !== undefined) {
      event.preventDefault();
      setPicked(next);
    } else if (event.key === "Escape") {
      setPicked(null);
    }
  }

  const activeValue = active === null ? null : values[active];

  return (
    <div
      className="cab-chart"
      ref={boxRef}
      role="group"
      tabIndex={0}
      aria-label={`${title}, график по дням. Стрелки влево и вправо переключают дни.`}
      onPointerMove={pickByPointer}
      onPointerDown={pickByPointer}
      // Палец «уходит» сразу после касания: подсказка остаётся, пока не тронут другое место.
      onPointerLeave={(event) => {
        if (event.pointerType !== "touch") setPicked(null);
      }}
      onKeyDown={pickByKey}
      onBlur={() => setPicked(null)}
    >
      <svg width={width} height={HEIGHT} aria-hidden="true">
        {ticks.map((value) => {
          return (
            <g key={value}>
              <line
                className="cab-chart__grid"
                x1={PAD.left}
                x2={width - PAD.right}
                y1={y(value)}
                y2={y(value)}
              />
              <text className="cab-chart__tick" x={PAD.left - 8} y={y(value) + 4} textAnchor="end">
                {tickText(value)}
              </text>
            </g>
          );
        })}
        {points.map((point, index) =>
          index % labelEvery === 0 ? (
            <text
              className="cab-chart__tick"
              x={x(index)}
              y={HEIGHT - 8}
              textAnchor={index === 0 && points.length > 1 ? "start" : "middle"}
              key={point.date}
            >
              {shortDay(point.date)}
            </text>
          ) : null,
        )}
        {active !== null ? (
          <line
            className="cab-chart__cursor"
            x1={x(active)}
            x2={x(active)}
            y1={PAD.top}
            y2={HEIGHT - PAD.bottom}
          />
        ) : null}
        {runs.map((run) =>
          run.length === 1 ? (
            // Одинокий день линией не нарисовать.
            <circle
              className="cab-chart__dot"
              cx={x(run[0])}
              cy={y(values[run[0]] ?? 0)}
              r={4}
              key={run[0]}
            />
          ) : (
            <polyline
              className="cab-chart__line"
              points={run.map((index) => `${x(index)},${y(values[index] ?? 0)}`).join(" ")}
              key={run[0]}
            />
          ),
        )}
        {active !== null && activeValue !== null ? (
          <circle className="cab-chart__dot" cx={x(active)} cy={y(activeValue)} r={5} />
        ) : null}
      </svg>
      <div
        className="cab-chart__tip"
        role="status"
        hidden={active === null}
        style={
          active === null
            ? undefined
            : x(active) > width / 2
              ? { right: width - x(active) + 12 }
              : { left: x(active) + 12 }
        }
      >
        {active === null ? null : (
          <>
            <strong>{activeValue === null ? "Нет данных" : format(activeValue)}</strong>
            <span>{shortDay(points[active].date)}</span>
          </>
        )}
      </div>
    </div>
  );
}
