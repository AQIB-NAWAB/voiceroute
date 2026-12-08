"use client";

import { useEffect, useRef } from "react";

interface AudioScopeProps {
  rms: number;
  dbfs: number;
  active: boolean;
  silentLegAlert: boolean;
}

const BAR_COUNT = 28;

export function AudioScope({ rms, active, silentLegAlert }: AudioScopeProps) {
  const historyRef = useRef<number[]>(new Array(BAR_COUNT).fill(0.08));
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    const level = active ? Math.min(1, Math.max(0.1, rms * 4.8)) : 0.08;
    historyRef.current = [...historyRef.current.slice(1), level];

    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const dpr = window.devicePixelRatio || 1;
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    if (canvas.width !== width * dpr || canvas.height !== height * dpr) {
      canvas.width = width * dpr;
      canvas.height = height * dpr;
    }

    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);

    const bars = historyRef.current;
    const gap = 4;
    const barW = Math.max(2.5, (width - gap * (BAR_COUNT - 1)) / BAR_COUNT);

    bars.forEach((val, idx) => {
      const h = Math.max(3, val * (height - 4));
      const x = idx * (barW + gap);
      const y = (height - h) / 2;

      if (silentLegAlert) {
        ctx.fillStyle = "#dc2626";
      } else if (active) {
        ctx.fillStyle = idx >= BAR_COUNT - 6 ? "#059669" : "#18181b";
      } else {
        ctx.fillStyle = "#d4d4d8";
      }

      ctx.beginPath();
      ctx.roundRect(x, y, barW, h, 2);
      ctx.fill();
    });
  }, [rms, active, silentLegAlert]);

  return (
    <div className="rounded-xl bg-zinc-50 px-3.5 py-2.5 ring-1 ring-zinc-200/80">
      <div className="flex items-center justify-between text-xs">
        <span className="font-medium text-zinc-600">
          {silentLegAlert
            ? "Warning: No caller audio detected (>5s)"
            : active
              ? "Live microphone audio"
              : "Audio check ready"}
        </span>
        <span
          className={`inline-flex items-center gap-1.5 text-[11px] font-medium ${
            silentLegAlert
              ? "text-red-600"
              : active
                ? "text-emerald-700"
                : "text-zinc-400"
          }`}
        >
          <span
            className={`h-2 w-2 rounded-full ${
              silentLegAlert
                ? "bg-red-500 animate-pulse"
                : active
                  ? "bg-emerald-500 animate-pulse"
                  : "bg-zinc-300"
            }`}
          />
          {active ? "Live" : "Idle"}
        </span>
      </div>
      <canvas ref={canvasRef} className="mt-2 block h-8 w-full" />
    </div>
  );
}
