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

test("chat: attach, ask for a reel, pick a title, ask for a change, reload", async ({ page }) => {
  const dir = mkdtempSync(join(tmpdir(), "lsa-e2e-"));
  const clips = [clip(dir, "plating.mp4", "1920x1080"), clip(dir, "bite.mp4", "1080x1920")];
  const errors: string[] = [];
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  page.on("pageerror", (e) => errors.push(e.message));
  await page.setViewportSize({ width: 1360, height: 900 });

  await page.goto("/");
  await expect(page.getByRole("heading", { name: "What are we making?" })).toBeVisible();
  await page.screenshot({ path: "e2e-results/1-empty.png" });

  await page.getByTestId("file-input").setInputFiles(clips);
  await expect(page.getByRole("list", { name: "Attached files" }).locator("video")).toHaveCount(2);
  const box = page.getByLabel("Message");
  await box.fill("Here's my Hana Don shoot. Make me a reel, cosy and upbeat.");
  await box.press("Enter");

  const messages = page.getByTestId("messages");
  await expect(messages.getByText("Make me a reel, cosy and upbeat.")).toBeVisible();
  await expect(messages.getByText("plating.mp4")).toBeVisible();
  await expect(messages.locator("strong", { hasText: "first cut" })).toBeVisible(); // Markdown.
  await expect(messages.getByText("steps")).toBeVisible(); // Folded activity.

  // The editor's choice, rendered by @a2ui/react.
  const choice = messages.locator("[data-surface]");
  await expect(choice.getByText("Which title?")).toBeVisible();
  await expect(page.getByTestId("preview-video")).toHaveAttribute("src", /preview\.mp4/);
  await expect(page.getByRole("list", { name: "Timeline" }).locator("li")).toHaveCount(2);
  await page.screenshot({ path: "e2e-results/2-first-cut.png" });

  await choice.getByRole("button", { name: "Soho's best don" }).click();
  await expect(messages.locator("p", { hasText: /^Soho's best don$/ })).toBeVisible();
  await expect(messages.getByText("over the opening")).toBeVisible();
  await expect(choice).toHaveCount(0);
  await expect(page.getByText("Text over the reel: Soho's best don.")).toBeVisible();

  await box.fill("Slow the second clip down.");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(messages.getByText("half speed")).toBeVisible();
  await expect(page.getByLabel("Preview").getByText("4.5s")).toBeVisible(); // 1.5 + 3.0
  await page.screenshot({ path: "e2e-results/3-edited.png" });

  // A reload replays the conversation.
  await page.reload();
  await expect(messages.getByText("half speed")).toBeVisible();
  await expect(messages.getByText("Make me a reel, cosy and upbeat.")).toBeVisible();

  // A new chat starts empty.
  await page.getByRole("button", { name: "New chat" }).click();
  await expect(page.getByRole("heading", { name: "What are we making?" })).toBeVisible();
  await expect(page.getByText("Your cut will play here.")).toBeVisible();

  // Narrow screens: chat first, preview behind a toggle.
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.getByLabel("Message")).toBeVisible();
  await page.getByRole("button", { name: "Preview" }).click();
  await expect(page.getByText("Your cut will play here.")).toBeVisible();

  expect(errors).toEqual([]);
});
