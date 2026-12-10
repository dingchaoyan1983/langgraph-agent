// Passed to browser_run_code_unsafe. Set `scenario` to "long" or "tools" before running.
async (page) => {
  const scenario = "long";
  await page.addInitScript(() => {
    window.__perf = { long: [], gaps: [], mark: 0 };
    new PerformanceObserver((list) => list.getEntries().forEach((e) => window.__perf.long.push({ at: e.startTime, ms: e.duration }))).observe({ type: "longtask", buffered: true });
    let last = performance.now();
    const tick = (now) => {
      window.__perf.gaps.push({ at: now, ms: now - last });
      last = now;
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });
  // A typical user's machine is slower than the one measuring: 4x throttled CPU.
  await (await page.context().newCDPSession(page)).send("Emulation.setCPUThrottlingRate", { rate: 4 });
  await page.goto("http://127.0.0.1:5173/");
  await page.getByRole("textbox", { name: "消息" }).fill(scenario);
  await page.evaluate(() => { window.__perf.mark = performance.now(); });
  await page.getByRole("button", { name: "发送" }).click();
  const began = Date.now();
  await page.getByRole("button", { name: "停止" }).waitFor({ timeout: 30000 });
  await page.getByRole("button", { name: "发送" }).waitFor({ timeout: 180000 });
  const wallMs = Date.now() - began;
  const result = await page.evaluate(() => {
    const { mark } = window.__perf;
    const long = window.__perf.long.filter((e) => e.at >= mark).map((e) => e.ms);
    const sorted = window.__perf.gaps.filter((e) => e.at >= mark).map((e) => e.ms).sort((a, b) => a - b);
    return {
      longTaskCount: long.length,
      longTaskTotalMs: Math.round(long.reduce((sum, d) => sum + d, 0)),
      longTaskMaxMs: Math.round(Math.max(0, ...long)),
      maxFrameGapMs: Math.round(sorted.at(-1) ?? 0),
      p95FrameGapMs: Math.round(sorted[Math.floor(sorted.length * 0.95)] ?? 0),
      domNodes: document.querySelectorAll("*").length,
    };
  });
  return { scenario, wallMs, ...result };
}
