/** Run with `node --test apps/web/tests/codex-login.test.ts`. */
import assert from "node:assert/strict"
import { test } from "node:test"

import { remainingLabel, safeMessage, trustedVerificationUrl } from "../src/lib/codex-login.ts"

test("only https OpenAI addresses become links", () => {
  assert.equal(trustedVerificationUrl("https://auth.openai.com/codex/device"), "https://auth.openai.com/codex/device")
  assert.equal(trustedVerificationUrl("https://chatgpt.com/device"), "https://chatgpt.com/device")
  for (const url of [
    "http://auth.openai.com/codex/device",
    "https://auth.openai.com.evil.test/",
    "https://evilopenai.com/",
    "https://auth.openai.com@evil.test/",
    "https://user:pw@auth.openai.com/",
    "https://auth.openai.com:8443/",
    "javascript:alert(1)",
    "",
  ]) assert.equal(trustedVerificationUrl(url), null, url)
})

test("only short Korean sentences are shown from the server", () => {
  assert.equal(safeMessage("이미 진행 중인 로그인이 있습니다.", "대체"), "이미 진행 중인 로그인이 있습니다.")
  for (const detail of [
    null, undefined, "", "Not Found", "<html>오류</html>",
    '{"detail":[{"input":"회사"}]}', "오류\nstack trace", "\u001b[31m오류", "가".repeat(201),
  ]) assert.equal(safeMessage(detail, "대체"), "대체")
})

test("remaining time never goes below zero", () => {
  assert.equal(remainingLabel(900_000), "15:00")
  assert.equal(remainingLabel(61_500), "1:02")
  assert.equal(remainingLabel(-5), "0:00")
})
