import assert from "node:assert/strict";
import { test } from "node:test";

import {
  apiOrigin,
  buildCsp,
  headerList,
  inlineScriptHashes,
  toCloudflare,
  toNginx,
} from "./security-headers.mjs";

test("hashes only inline scripts", () => {
  const html = '<script src="/a.js"></script><script>var a=1</script><script data-x="">b</script>';
  const hashes = inlineScriptHashes(html);
  assert.equal(hashes.length, 2);
  assert.ok(hashes.every((h) => /^'sha256-[A-Za-z0-9+/]+=*'$/.test(h)));
});

test("connect-src is self plus the backend origin, nothing else", () => {
  assert.equal(apiOrigin("https://asc-dev.x.ts.net/"), "https://asc-dev.x.ts.net");
  const csp = buildCsp({ apiUrl: "https://asc-dev.x.ts.net", hashes: [] });
  assert.match(csp, /connect-src 'self' https:\/\/asc-dev\.x\.ts\.net(;|$)/);
  assert.match(csp, /frame-ancestors 'none'/);
  assert.doesNotMatch(csp, /script-src[^;]*unsafe/);
});

test("both formats carry the four headers", () => {
  const headers = headerList(
    buildCsp({ apiUrl: "http://localhost:8000", hashes: ["'sha256-a='"] }),
  );
  for (const out of [toCloudflare(headers), toNginx(headers)]) {
    for (const name of [
      "Content-Security-Policy",
      "X-Content-Type-Options",
      "X-Frame-Options",
      "Referrer-Policy",
    ])
      assert.ok(out.includes(name), name);
  }
});
