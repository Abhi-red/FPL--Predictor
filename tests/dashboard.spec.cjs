const { test, expect } = require("playwright/test");
const fs = require("node:fs");
const path = require("node:path");
const root = path.resolve(__dirname, "../site");
const squad = JSON.parse(fs.readFileSync(path.join(root, "data/squad.json")));
async function open(page, manager = null, squadData = squad) {
  await page.route("https://dashboard.test/**", (route) => {
    const url = new URL(route.request().url());
    if (url.pathname === "/data/manager.json") return route.fulfill(manager ? { json: manager } : { status: 404, body: "missing" });
    if (url.pathname === "/data/squad.json") return route.fulfill({ json: squadData });
    const file = path.join(
      root,
      url.pathname === "/" ? "index.html" : url.pathname,
    );
    const type = file.endsWith(".js")
      ? "application/javascript"
      : file.endsWith(".css")
        ? "text/css"
        : file.endsWith(".json")
          ? "application/json"
          : "text/html";
    return route.fulfill({ body: fs.readFileSync(file), contentType: type });
  });
  await page.goto("https://dashboard.test/");
}
test("overview preserves squad, totals and captain and exposes freshness", async ({
  page,
}) => {
  await open(page);
  await page.route("**/data/meta.json", (route) =>
    route.fulfill({
      json: {
        ...JSON.parse(fs.readFileSync(path.join(root, "data/meta.json"))),
        generated_at: new Date(Date.now() - 9 * 86400000).toISOString(),
      },
    }),
  );
  await page.reload();
  await expect(page.getByRole("tab", { name: "Overview" })).toHaveAttribute(
    "aria-selected",
    "true",
  );
  await expect(page.locator("#pitch .player-card")).toHaveCount(11);
  await expect(page.locator("#bench .player-card")).toHaveCount(4);
  await expect(page.locator("#projectedPoints")).toHaveText(
    squad.predicted_points.toFixed(1),
  );
  await expect(page.locator('#pitch [data-captain="true"]')).toContainText(
    squad.captain.web_name,
  );
  await expect(page.locator("#freshness")).toContainText(
    "Potentially outdated",
  );
});
test("search, club filters, sorting and keyboard details work", async ({
  page,
}) => {
  await open(page);
  await page.getByRole("tab", { name: "Players", exact: true }).click();
  await page.getByLabel("Search players").fill("Saka");
  const players = JSON.parse(
    fs.readFileSync(path.join(root, "data/players.json")),
  ).players;
  await expect(page.locator("#playersBody tr[data-id]")).toHaveCount(
    players.filter((p) =>
      (p.web_name + " " + p.team).toLowerCase().includes("saka"),
    ).length,
  );
  await page.getByRole("button", { name: "View Saka", exact: true }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).not.toBeVisible();
  await expect(
    page.getByRole("button", { name: "View Saka", exact: true }),
  ).toBeFocused();
  await page.getByLabel("Search players").fill("no-such-player");
  await expect(page.locator("#playersBody")).toContainText("No players match");
  await page.getByRole("button", { name: "Clear filters" }).click();
  await page.getByLabel("Club", { exact: true }).selectOption("Arsenal");
  const clubs = await page
    .locator("#playersBody tr[data-id] td:nth-child(2)")
    .allTextContents();
  expect(clubs.length).toBeGreaterThan(0);
  expect(clubs.every((x) => x === "Arsenal")).toBeTruthy();
  await page.getByRole("button", { name: "Sort by Predicted points" }).click();
  await expect(page.locator('th[data-sort="adjusted_points"]')).toHaveAttribute(
    "aria-sort",
    "ascending",
  );
});
test("external text stays text and unsafe news links are omitted", async ({
  page,
}) => {
  await open(page);
  await page.route("**/data/players.json", async (route) => {
    const data = JSON.parse(
      fs.readFileSync(path.join(root, "data/players.json")),
    );
    data.players[0].web_name = "<img src=x onerror=alert(1)>";
    data.players[0].adjustment_reason = "<script>bad()</script>";
    data.players[0].news_url = "javascript:alert(1)";
    await route.fulfill({ json: data });
  });
  await page.reload();
  await page.getByRole("tab", { name: "Players", exact: true }).click();
  await page.getByLabel("Search players").fill("<img");
  await page.locator("#playersBody button").click();
  await expect(page.locator("#drawerBody img, #drawerBody script")).toHaveCount(
    0,
  );
  await expect(page.locator("#drawerBody a")).toHaveCount(0);
});
test("failed squad fetch leaves players usable", async ({ page }) => {
  await open(page);
  await page.route("**/data/squad.json", (route) =>
    route.fulfill({ status: 500, body: "error" }),
  );
  await page.reload();
  await expect(page.locator("#pitch")).toContainText("Squad unavailable");
  await page.getByRole("tab", { name: "Players", exact: true }).click();
  expect(
    await page.locator("#playersBody tr[data-id]").count(),
  ).toBeGreaterThan(100);
});
test("responsive layout and modal focus remain usable", async ({ page }) => {
  await open(page);
  for (const width of [375, 768, 1440]) {
    await page.setViewportSize({ width, height: 1000 });
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBeTruthy();
    const rows = await page
      .locator("#pitch .pitch-row")
      .evaluateAll((rows) =>
        rows.map((r) =>
          Array.from(r.children).map((c) => c.getBoundingClientRect().top),
        ),
      );
    expect(
      rows.every((row) => row.every((top) => Math.abs(top - row[0]) < 2)),
    ).toBeTruthy();
  }
  await page.emulateMedia({ reducedMotion: "reduce", colorScheme: "dark" });
  await page.locator("#pitch .player-card").first().click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Close player details" }),
  ).toBeFocused();
  await page.keyboard.press("Shift+Tab");
  expect(
    await page.evaluate(() =>
      document.querySelector("#drawer").contains(document.activeElement),
    ),
  ).toBeTruthy();
});

test("missing statistics, long names, zoom and timestamp boundary are readable", async ({
  page,
}) => {
  await open(page);
  await page.route("**/data/squad.json", (route) => {
    const data = structuredClone(squad);
    data.xi[0].web_name =
      "A very long player name that should remain accessible";
    return route.fulfill({ json: data });
  });
  await page.route("**/data/meta.json", (route) =>
    route.fulfill({
      json: {
        season: "2026-27",
        gameweek: 6,
        generated_at: new Date(Date.now() - 7 * 86400000).toISOString(),
      },
    }),
  );
  await page.reload();
  await expect(page.locator("#freshness")).toContainText("Weekly snapshot");
  await page.setViewportSize({ width: 375, height: 1000 });
  await page.evaluate(() => (document.documentElement.style.fontSize = "200%"));
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBeTruthy();
  await page.getByRole("tab", { name: "Players", exact: true }).click();
  await page.getByLabel("Search players").fill("Saka");
  await page.getByRole("button", { name: "View Saka", exact: true }).click();
  await expect(page.locator("#drawerBody")).not.toContainText("undefined");
  await expect(page.locator("#drawerBody")).not.toContainText("NaN");
});
test("missing explanation and players are handled without hiding the squad", async ({
  page,
}) => {
  await open(page);
  await page.route("**/data/players.json", (route) =>
    route.fulfill({ status: 500, body: "unavailable" }),
  );
  await page.route("**/data/explanation.json", (route) =>
    route.fulfill({ status: 500, body: "unavailable" }),
  );
  await page.reload();
  await expect(page.locator("#pitch .player-card")).toHaveCount(11);
  await page.locator("#pitch .player-card").first().click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await expect(page.locator("#drawerBody")).toContainText("—");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).not.toBeVisible();
  await page.getByRole("tab", { name: "Players", exact: true }).click();
  await expect(page.locator("#playersBody")).toContainText(
    "Player predictions unavailable",
  );
  await page.getByRole("tab", { name: "Insights", exact: true }).click();
  await expect(page.locator("#explanation")).toContainText(
    "Gameweek insights unavailable",
  );
});

test("late data responses preserve modal trigger focus", async ({ page }) => {
  await open(page);
  let release;
  const gate = new Promise((resolve) => (release = resolve));
  await page.route("**/data/players.json", async (route) => {
    await gate;
    await route.fulfill({
      json: JSON.parse(fs.readFileSync(path.join(root, "data/players.json"))),
    });
  });
  await page.reload();
  await expect(page.locator("#pitch .player-card")).toHaveCount(11);
  const trigger = page.locator("#pitch .player-card").first();
  const id = await trigger.getAttribute("data-id");
  await trigger.click();
  release();
  await expect(page.locator("#playerCount")).toContainText(
    String(
      JSON.parse(fs.readFileSync(path.join(root, "data/players.json"))).players
        .length,
    ),
  );
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).not.toBeVisible();
  await expect(page.locator(`#pitch button[data-id="${id}"]`)).toBeFocused();
});
test("pending squad stays in a loading state while other data is usable", async ({
  page,
}) => {
  await open(page);
  let release;
  const gate = new Promise((resolve) => (release = resolve));
  await page.route("**/data/squad.json", async (route) => {
    await gate;
    await route.fulfill({ json: squad });
  });
  await page.reload();
  await expect(page.locator("#playerCount")).toContainText("players");
  await expect(page.locator("#pitch")).toContainText("Loading squad");
  release();
  await expect(page.locator("#pitch .player-card")).toHaveCount(11);
});

const managerFixture = () => ({
  status: "transfer", started_gameweek: 7, horizon_gameweeks: 6,
  bank: 2.3, free_transfers: 2, free_transfers_next: 1, transfer_cost: 4,
  baseline_points: 50, projected_points: 53, projected_gain: 3,
  baseline_horizon_points: 280, horizon_points: 295, horizon_gain: 15,
  transfers: [{ out: squad.xi[0], in: squad.xi[1] }],
  targets: [{ out: squad.xi[0], in: squad.xi[2], cost: 0.5,
    gain_next: 2, gain_horizon: 9, affordable: true, reason: "Stronger fixtures" }],
  chip: { recommended: "none", reason: "Save for doubles", projected_gain: 0, planned_gameweek: 25 },
  chips_remaining: ["wildcard", "free_hit", "bench_boost", "triple_captain"],
  bench_points: 12, bench_expected_contribution: 1.2,
});
test("persistent team reports bank, net gains, transfers and ranked alternatives", async ({ page }) => {
  await open(page, managerFixture());
  const report = page.locator("#managerReport");
  await expect(report).toBeVisible();
  await expect(report).toContainText("£2.3m");
  await expect(report).toContainText("50.0 → 53.0");
  await expect(report).toContainText("280.0 → 295.0");
  await expect(report).toContainText("4 pts");
  await expect(report).toContainText("OUT");
  await expect(report).toContainText("Stronger fixtures");
  await expect(report).toContainText("GW25");
  await expect(report).toContainText("Bench Boost");
  await expect(page.locator("#benchProjection")).toContainText("1.2 pts expected substitution contribution");
  await expect(page.locator("#benchProjection")).toContainText("12.0 pts nominal bench projection");
  await expect(page.locator("#squadSummary")).toContainText("£2.3m in bank");
});
test("hold decision and embedded fallback work without standalone report", async ({ page }) => {
  const manager = { ...managerFixture(), status: "hold", transfers: [], targets: [] };
  await open(page, null, { ...squad, manager });
  await expect(page.locator("#managerReport")).toContainText("Hold the squad");
  await expect(page.locator("#managerReport")).not.toContainText("Ranked alternatives");
});
test("missing manager preserves legacy squad and player research", async ({ page }) => {
  const legacySquad = structuredClone(squad);
  delete legacySquad.manager;
  await open(page, null, legacySquad);
  await expect(page.locator("#managerReport")).toBeHidden();
  await expect(page.locator("#pitch .player-card")).toHaveCount(11);
  await page.getByRole("tab", { name: "Players", exact: true }).click();
  expect(await page.locator("#playersBody tr[data-id]").count()).toBeGreaterThan(100);
});
test("manager text is escaped and malformed numbers stay readable at mobile sizes", async ({ page }) => {
  const manager = managerFixture();
  manager.status = "<img src=x onerror=alert(1)>";
  manager.bank = "Infinity";
  manager.targets[0].reason = "<script>bad()</script>";
  manager.chip.reason = "<img src=x onerror=alert(1)>";
  manager.transfers[0].in = { ...squad.xi[1], web_name: "<img src=x onerror=alert(1)>" };
  const bench = squad.bench.map((p, i) => ({ ...p, play_probability: 0.8, expected_minutes: 65, bench_order: i + 1 }));
  await open(page, manager, { ...squad, bench });
  await expect(page.locator("#managerReport script, #managerReport img")).toHaveCount(0);
  await expect(page.locator("#managerReport")).toContainText("<script>bad()</script>");
  await expect(page.locator("#managerReport")).not.toContainText("Infinity");
  await expect(page.locator("#bench")).toContainText("80% play");
  await expect(page.locator("#bench")).toContainText("65 min");
  for (const width of [320, 375, 768, 1440]) {
    await page.setViewportSize({ width, height: 1000 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
  }
});

test("draft and recorded decisions are explicit and double fixtures are readable", async ({ page }) => {
  const manager = { ...managerFixture(), decision_status: "draft", is_committed: false };
  const xi = squad.xi.map((p, i) => i ? p : { ...p, opponent_team: ["Arsenal", "Chelsea"], was_home: [true, false] });
  await open(page, manager, { ...squad, xi });
  await expect(page.locator("#managerReport")).toContainText("Proposed team");
  await expect(page.locator("#pitch")).toContainText("ARS (H) / CHE (A)");
  await page.route("**/data/manager.json", (route) => route.fulfill({ json: { ...manager, decision_status: "committed", is_committed: true } }));
  await page.reload();
  await expect(page.locator("#managerReport")).toContainText("Recorded team decision");
});
test("active chips describe scoring and malformed standalone report falls back", async ({ page }) => {
  const manager = { ...managerFixture(), status: "initial_selection", horizon_gameweeks: [7, 8, 9, 10, 11, 12], transfers: [], chip: { recommended: "bench_boost", reason: "Playing bench", projected_gain: 12 } };
  await open(page, { status: [] }, { ...squad, manager });
  await expect(page.locator("#managerReport")).toContainText("The first selection");
  await expect(page.locator("#managerReport")).toContainText("6-gameweek plan");
  await expect(page.locator("#squadSummary")).toContainText("All 15 · Bench Boost included");
  await expect(page.locator("#benchProjection")).toContainText("Bench Boost scores all 15");
  await page.route("**/data/manager.json", (route) => route.fulfill({ json: { ...manager, chip: { recommended: "triple_captain" } } }));
  await page.reload();
  await expect(page.locator("#squadSummary")).toContainText("Triple Captain included");
});

test("manager projections prefer finite zero and fall back to news-adjusted predictions", async ({ page }) => {
  await open(page);
  const data = JSON.parse(fs.readFileSync(path.join(root, "data/players.json")));
  const player = data.players[0];
  player.web_name = "Manager forecast test";
  player.manager_points = 0;
  player.adjusted_points = 9;
  player.raw_points = 8;
  await page.route("**/data/players.json", (route) => route.fulfill({ json: data }));
  await page.reload();
  await page.getByRole("tab", { name: "Players", exact: true }).click();
  await page.getByLabel("Search players").fill(player.web_name);
  await expect(page.locator("#playersBody .predicted-cell")).toHaveText("0.00");
  await page.locator("#playersBody button").click();
  await expect(page.locator("#drawerBody .detail-projection strong")).toHaveText("0.00");
  await expect(page.locator("#drawerBody")).toContainText("Availability-aware projected points");
  await page.keyboard.press("Escape");
  player.manager_points = "Infinity";
  await page.reload();
  await page.getByRole("tab", { name: "Players", exact: true }).click();
  await page.getByLabel("Search players").fill(player.web_name);
  await expect(page.locator("#playersBody .predicted-cell")).toHaveText("9.00");
  delete player.manager_points;
  await page.reload();
  await page.getByRole("tab", { name: "Players", exact: true }).click();
  await page.getByLabel("Search players").fill(player.web_name);
  await expect(page.locator("#playersBody .predicted-cell")).toHaveText("9.00");
});

test("initial selection shows projections without gains against an absent team", async ({ page }) => {
  const manager = { ...managerFixture(), status: "initial_selection", transfers: [], baseline_points: 0, baseline_horizon_points: 0, projected_points: 61.2, horizon_points: 386.8, projected_gain: 61.2, horizon_gain: 386.8 };
  await open(page, manager);
  const comparisons = page.locator("#managerReport .manager-comparisons");
  await expect(comparisons).toContainText("Next gameweek projection");
  await expect(comparisons).toContainText("6-gameweek projection");
  await expect(comparisons).toContainText("61.2");
  await expect(comparisons).toContainText("386.8");
  await expect(comparisons).not.toContainText("baseline → updated");
  await expect(comparisons).not.toContainText("gain after hit");
  await expect(page.locator("#managerReport")).toContainText("no previous team baseline");
});
