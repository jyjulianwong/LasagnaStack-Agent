import { execFileSync } from "node:child_process";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { expect, test } from "@playwright/test";

function clip(dir: string, name: string, size: string): string {
  const path = join(dir, name);
  execFileSync("ffmpeg", [
    "-loglevel", "error", "-y", "-f", "lavfi", "-i", `testsrc2=size=${size}:rate=30`,
    "-t", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p", path,
  ]);
  return path;
}

test("upload, request changes, approve, see the saved result", async ({ page }) => {
  const dir = mkdtempSync(join(tmpdir(), "lsa-e2e-"));
  const clips = [clip(dir, "plating.mp4", "1920x1080"), clip(dir, "bite.mp4", "1080x1920")];
  const errors: string[] = [];
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  page.on("pageerror", (e) => errors.push(e.message));

  await page.goto("/");
  await page.getByTestId("file-input").setInputFiles(clips);
  await expect(page.getByRole("list", { name: "Clips" }).locator("video")).toHaveCount(2);
  await page.getByLabel("Brief").fill("Hana Don, Soho. Cosy and upbeat.");
  await page.getByLabel("Project name").fill("Hana Don");
  await page.screenshot({ path: "e2e-results/1-form.png", fullPage: true });
  await page.getByRole("button", { name: "Edit the reel" }).click();

  // The review card, rendered by @a2ui/react from the backend's A2UI messages.
  const review = page.locator('[data-surface="review"]');
  await expect(review.getByText("Review the cut")).toBeVisible();
  await expect(review.locator("video")).toHaveAttribute("src", /preview\.mp4/);
  await expect(page.getByText("Your turn: review the cut")).toBeVisible();
  await expect(page.locator('[data-surface="progress"]').getByText("First cut done.")).toBeVisible();
  await page.screenshot({ path: "e2e-results/2-review.png", fullPage: true });

  await review.getByRole("textbox").fill("Open on the bite instead.");
  await review.getByRole("button", { name: "Request changes" }).click();
  await expect(page.locator('[data-surface="progress"]').getByText("asked for changes")).toBeVisible();

  // A second review card after the "fix"; approve it.
  await expect(review.getByRole("button", { name: "Approve and style it" })).toBeVisible();
  await review.getByRole("button", { name: "Approve and style it" }).click();

  const result = page.locator('[data-surface="result"]');
  await expect(result.getByText(/Saved to CapCut/)).toBeVisible();
  await expect(result.getByText(/Open on the bite instead\./)).toBeVisible();
  await expect(result.locator("video")).toHaveAttribute("src", /final\.mp4/);
  await expect(page.getByText("Saved to CapCut").first()).toBeVisible();
  await expect(review).toHaveCount(0);
  await page.screenshot({ path: "e2e-results/3-done.png", fullPage: true });

  expect(errors).toEqual([]);
});
