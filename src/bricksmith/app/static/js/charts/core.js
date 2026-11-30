// The chart base: design-system tokens read from the page, and one ECharts instance per chart that is created on
// mount, resized with its container and disposed on unmount.
import { html, useEffect, useRef } from "../lib.js";

const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

// The current theme's colours: read on every draw, so a theme switch redraws with the right ones.
export function tokens() {
  return {
    text: css("--text"), muted: css("--muted"), border: css("--border"), surface: css("--surface"),
    surface2: css("--surface-2"), accent: css("--accent"), band: css("--band"),
    red: css("--red"), yellow: css("--yellow"), green: css("--green"),
    series: [1, 2, 3, 4, 5, 6].map((n) => css("--series-" + n)),
  };
}

export const LIGHTS = { red: "▲ Red", yellow: "◆ Yellow", green: "● Green" };

// A chart on its own canvas. `build(tokens)` returns the option; `onPick(params)` receives a click on a drawn item.
export function Chart({ build, onPick, summary, theme, testid, tall }) {
  const host = useRef(null);
  const chart = useRef(null);
  const pick = useRef(onPick);
  pick.current = onPick;
  useEffect(() => {
    const echarts = window.echarts;
    if (!host.current || !echarts) return undefined;
    const instance = echarts.init(host.current, null, { renderer: "canvas" });
    chart.current = instance;
    instance.on("click", (params) => { if (pick.current) pick.current(params); });
    const observer = new ResizeObserver(() => instance.resize());
    observer.observe(host.current);
    return () => { observer.disconnect(); instance.dispose(); chart.current = null; };
  }, []);
  useEffect(() => {
    // A microtask: the page applies the theme attribute in a parent effect that runs after this one in the same flush.
    let live = true;
    Promise.resolve().then(() => { if (live && chart.current) chart.current.setOption(build(tokens()), true); });
    return () => { live = false; };
  }, [build, theme]);
  return html`<div ref=${host} class=${tall ? "chart tall" : "chart"} data-test=${testid || "chart"} role="img"
    aria-label=${summary}></div>`;
}
