export interface PricingSelection {
  minutesPerMonth: number;
  carrier: "twilio" | "telnyx";
  hosting: "livekit_cloud" | "self_hosted";
  stt: "deepgram_nova3" | "openai_transcribe";
  llm: "gemini_live" | "gpt_4o_mini" | "gpt_4o" | "claude_haiku" | "openai_realtime";
  tts: "deepgram_aura" | "cartesia" | "elevenlabs";
  wrapper: "retell" | "vapi";
  migrationBuildCostUsd: number;
}

export interface MonthlyComparison {
  customPerMinUsd: number;
  wrapperPerMinUsd: number;
  isSpeechToSpeech: boolean;
  breakdownPerMin: {
    telephony: number;
    transport: number;
    stt: number;
    llm: number;
    tts: number;
  };
  customMonthlyUsd: number;
  wrapperMonthlyUsd: number;
  monthlySavingsUsd: number;
  annualSavingsUsd: number;
  savingsPct: number;
  breakevenDays: number | null;
  breakevenMonths: number | null;
}

// Per-minute realistic averages assuming ~550 TTS chars/min and ~1,400 prompt + 180 output tokens/min
export function calculateMonthlyComparison(sel: PricingSelection): MonthlyComparison {
  const telephony = sel.carrier === "twilio" ? 0.0085 : 0.005;
  const transport = sel.hosting === "livekit_cloud" ? 0.004 : 0.001;
  const isSpeechToSpeech = sel.llm === "gemini_live" || sel.llm === "openai_realtime";

  let stt = 0;
  let llm = 0;
  let tts = 0;

  if (sel.llm === "gemini_live") {
    stt = 0;
    tts = 0;
    llm = 0.032;
  } else if (sel.llm === "openai_realtime") {
    stt = 0;
    tts = 0;
    llm = 0.068;
  } else {
    stt = sel.stt === "deepgram_nova3" ? 0.0043 : 0.006;
    llm =
      sel.llm === "gpt_4o_mini"
        ? 0.0028
        : sel.llm === "claude_haiku"
          ? 0.0062
          : 0.0145;
    tts =
      sel.tts === "deepgram_aura"
        ? 0.009
        : sel.tts === "cartesia"
          ? 0.0209
          : 0.048;
  }

  const customPerMinUsd = telephony + transport + stt + llm + tts;

  // Wrapper (Retell/Vapi) all-in effective rates: platform fee + telephony + LLM/TTS markup
  const baseWrapperFee = sel.wrapper === "retell" ? 0.115 : 0.135;
  const wrapperTtsAddon = !isSpeechToSpeech && sel.tts === "elevenlabs" ? 0.045 : 0.025;
  const wrapperLlmAddon =
    sel.llm === "openai_realtime"
      ? 0.08
      : sel.llm === "gpt_4o"
        ? 0.04
        : 0.018;
  const wrapperPerMinUsd = baseWrapperFee + wrapperTtsAddon + wrapperLlmAddon;

  const customMonthlyUsd = sel.minutesPerMonth * customPerMinUsd;
  const wrapperMonthlyUsd = sel.minutesPerMonth * wrapperPerMinUsd;
  const monthlySavingsUsd = Math.max(0, wrapperMonthlyUsd - customMonthlyUsd);
  const annualSavingsUsd = monthlySavingsUsd * 12;
  const savingsPct =
    wrapperPerMinUsd > 0
      ? ((wrapperPerMinUsd - customPerMinUsd) / wrapperPerMinUsd) * 100
      : 0;

  const breakevenMonths =
    monthlySavingsUsd > 0 ? sel.migrationBuildCostUsd / monthlySavingsUsd : null;
  const breakevenDays = breakevenMonths !== null ? Math.ceil(breakevenMonths * 30) : null;

  return {
    customPerMinUsd,
    wrapperPerMinUsd,
    isSpeechToSpeech,
    breakdownPerMin: { telephony, transport, stt, llm, tts },
    customMonthlyUsd,
    wrapperMonthlyUsd,
    monthlySavingsUsd,
    annualSavingsUsd,
    savingsPct,
    breakevenDays,
    breakevenMonths,
  };
}
