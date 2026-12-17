import { expect, test } from "@playwright/test";

import { registerInUi } from "./helpers";

// The built site sends a CSP (issue #189); the app must run under it without a single violation.
test("pages and a signed-in flow raise no CSP violation, and /privacy renders", async ({
  page,
}) => {
  const violations: string[] = [];
  page.on("console", (msg) => {
    if (/Content Security Policy|violates the following/i.test(msg.text()))
      violations.push(msg.text());
  });

  const response = await page.goto("/privacy");
  expect(response?.headers()["content-security-policy"]).toContain("frame-ancestors 'none'");
  expect(response?.headers()["x-content-type-options"]).toBe("nosniff");
  await expect(page.getByRole("heading", { name: "AI data policy", level: 1 })).toBeVisible();
  await expect(page.locator('a[href*="github.com"]')).toHaveCount(0);

  await page.goto("/");
  await expect(page.getByRole("link", { name: "AI data policy" }).first()).toHaveAttribute(
    "href",
    "/privacy",
  );

  await registerInUi(page);
  await page.getByRole("navigation").getByRole("link", { name: "New Analysis" }).click();
  await expect(page.getByRole("button", { name: "Analyze contract" })).toBeVisible();

  expect(violations).toEqual([]);
});
