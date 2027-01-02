"use client";

import { useCallback, useState, type KeyboardEvent, type PointerEvent } from "react";

import type { AnalyticsPoint } from "@/lib/adminApi";
import { formatDay, formatNumber, formatRub, formatShortDay } from "@/lib/adminFormat";

import { Segmented } from "../ui/Segmented";

type Measure = "spent" | "shows" | "clicks" | "results";

const MEASURES: { value: Measure; label: string }[] = [
  { value: "spent", label: "Расход" },
  { value: "shows", label: "Показы" },
  { value: "clicks", label: "Клики" },
  { value: "results", label: "Результаты" },
];

const HEIGHT = 240;
const PAD = { top: 16, right: 16, bottom: 28, left: 64 };

const show = (measure: Measure, value: number) =>
  measure === "spent" ? formatRub(value) : formatNumber(value);

/** Круглый верх шкалы: 1, 2 или 5 на степень десяти, четыре деления. */
function scaleTop(max: number, whole: boolean): number {
  if (max <= 0) return 4;
  const rough = max / 4;
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].map((n) => n * power).find((n) => n >= rough) ?? rough;
  return (whole ? Math.max(1, Math.ceil(step)) : step) * 4;
}

/** График по дням: один показатель, одна шкала. Дни без данных — разрыв, а не ноль. */
export function DailyChart({ points }: { points: AnalyticsPoint[] }) {
  const [measure, setMeasure] = useState<Measure>("spent");
  const [active, setActive] = useState<number | null>(null);
  const [width, setWidth] = useState(640);
  // Ширину берём сразу: наблюдатель в фоновой вкладке молчит, график вылез бы за экран.
  const measureBox = useCallback((box: HTMLDivElement) => {
    setWidth(box.clientWidth);
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(box);
    return () => observer.disconnect();
  }, []);

  const label = MEASURES.find((item) => item.value === measure)?.label ?? "";
  const values = points.map((point) => point[measure]);
  const top = scaleTop(Math.max(0, ...values.map((value) => value ?? 0)), measure !== "spent");
  const innerWidth = Math.max(1, width - PAD.left - PAD.right);
  const innerHeight = HEIGHT - PAD.top - PAD.bottom;
  const x = (index: number) =>
    PAD.left + (points.length > 1 ? (index / (points.length - 1)) * innerWidth : innerWidth / 2);
  const y = (value: number) => PAD.top + innerHeight - (value / top) * innerHeight;

  const line = values
    .map((value, index) => {
      if (value == null) return "";
      const start = index === 0 || values[index - 1] == null;
      return `${start ? "M" : "L"}${x(index).toFixed(1)} ${y(value).toFixed(1)}`;
    })
    .join("");
  // День без соседей линией не нарисовать, показываем точкой.
  const lonely = values.flatMap((value, index) =>
    value != null && values[index - 1] == null && values[index + 1] == null ? [index] : [],
  );

  const every = Math.max(1, Math.ceil(points.length / Math.max(2, Math.floor(innerWidth / 72))));
  const current = active != null && active < points.length ? active : null;
  const currentValue = current == null ? null : values[current];

  function follow(event: PointerEvent<SVGSVGElement>) {
    const left = event.currentTarget.getBoundingClientRect().left;
    const share = (event.clientX - left - PAD.left) / innerWidth;
    const index = Math.round(share * (points.length - 1));
    setActive(Math.min(points.length - 1, Math.max(0, index)));
  }

  function step(event: KeyboardEvent) {
    const last = points.length - 1;
    const from = current ?? last;
    const next = { ArrowLeft: from - 1, ArrowRight: from + 1, Home: 0, End: last }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    setActive(Math.min(last, Math.max(0, next)));
  }

  return (
    <div data-tour="analytics-chart">
      <div className="adm-chart__measures">
        <Segmented
          ariaLabel="Что показать на графике"
          value={measure}
          onChange={setMeasure}
          options={MEASURES}
        />
      </div>
      <div
        className="adm-chart"
        ref={measureBox}
        role="group"
        tabIndex={0}
        aria-label={`${label} по дням. Стрелками влево и вправо можно пройти по дням.`}
        onKeyDown={step}
        onFocus={() => setActive((index) => index ?? points.length - 1)}
        onBlur={() => setActive(null)}
      >
        <svg
          width={width}
          height={HEIGHT}
          aria-hidden="true"
          onPointerMove={follow}
          onPointerDown={follow}
          onPointerLeave={() => setActive(null)}
        >
          {[0, 1, 2, 3, 4].map((part) => {
            const value = (top / 4) * part;
            return (
              <g key={part}>
                <line
                  className={part ? "adm-chart__grid" : "adm-chart__axis"}
                  x1={PAD.left}
                  x2={width - PAD.right}
                  y1={y(value)}
                  y2={y(value)}
                />
                <text
                  className="adm-chart__tick"
                  x={PAD.left - 10}
                  y={y(value) + 4}
                  textAnchor="end"
                >
                  {show(measure, value)}
                </text>
              </g>
            );
          })}
          {points.map((point, index) =>
            index % every === 0 ? (
              <text
                key={point.date}
                className="adm-chart__tick"
                x={x(index)}
                y={HEIGHT - 8}
                textAnchor="middle"
              >
                {formatShortDay(point.date)}
              </text>
            ) : null,
          )}
          <path className="adm-chart__line" d={line} />
          {lonely.map((index) => (
            <circle
              key={index}
              className="adm-chart__dot"
              cx={x(index)}
              cy={y(values[index] ?? 0)}
              r={4}
            />
          ))}
          {current != null ? (
            <>
              <line
                className="adm-chart__cross"
                x1={x(current)}
                x2={x(current)}
                y1={PAD.top}
                y2={HEIGHT - PAD.bottom}
              />
              {currentValue != null ? (
                <circle className="adm-chart__dot" cx={x(current)} cy={y(currentValue)} r={5} />
              ) : null}
            </>
          ) : null}
        </svg>
        <div role="status">
          {current != null ? (
            <p
              className="adm-chart__tip"
              style={
                x(current) > width / 2
                  ? { right: width - x(current) + 12 }
                  : { left: x(current) + 12 }
              }
            >
              <strong>{currentValue == null ? "Нет данных" : show(measure, currentValue)}</strong>
              <span>{formatDay(points[current].date)}</span>
            </p>
          ) : null}
        </div>
      </div>

      <details className="adm-details">
        <summary>Показать таблицей</summary>
        <div className="adm-table-wrap" tabIndex={0} role="region" aria-label="Показатели по дням">
          <table className="adm-table">
            <thead>
              <tr>
                <th scope="col">День</th>
                {MEASURES.map((item) => (
                  <th scope="col" key={item.value}>
                    {item.label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {[...points].reverse().map((point) => (
                <tr key={point.date}>
                  <th scope="row">{formatDay(point.date)}</th>
                  {MEASURES.map(({ value }) => {
                    const number = point[value];
                    return (
                      <td key={value}>{number == null ? "нет данных" : show(value, number)}</td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </div>
  );
}
