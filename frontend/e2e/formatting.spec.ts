import { expect, test } from "@playwright/test";
import { dateTime, waterfallLabel } from "../src/lib/format";

test("calendar dates remain calendar dates and timestamps name their timezone", () => {
  const prior = process.env.TZ;
  process.env.TZ = "America/Chicago";
  try {
    expect(dateTime("2027-01-29")).toBe("Jan 29, 2027");
    expect(dateTime("2026-12-30T03:09:00Z")).toContain("CST");
    expect(dateTime("2026-12-30T03:09:00Z")).toContain("Dec 29, 2026");
  } finally {
    if (prior === undefined) delete process.env.TZ;
    else process.env.TZ = prior;
  }
});

test("legacy waterfall labels render percentages without exponent notation", () => {
  expect(waterfallLabel("Silver tier −1E+1%")).toBe("Silver tier −10%");
  expect(waterfallLabel("Volume ≥100 −2.5%")).toBe("Volume ≥100 −2.5%");
});
