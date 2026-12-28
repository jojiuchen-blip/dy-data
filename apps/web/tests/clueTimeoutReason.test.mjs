import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import test from "node:test";
import { createServer } from "vite";

test("真实超时和重新分配不误报总部治理", async (t) => {
  const server = await createServer({
    root: fileURLToPath(new URL("../", import.meta.url)),
    configFile: false, server: { middlewareMode: true, hmr: false },
    optimizeDeps: { noDiscovery: true }, logLevel: "silent",
  });
  t.after(() => server.close());
  const { displayClueReason: label } = await server.ssrLoadModule("/src/utils/userFacingLabels.ts");
  assert.equal(label(" first_sla_expired "), "首次跟进超时");
  assert.equal(label("sla_expired"), "首次跟进超时");
  assert.equal(label("protection_expired"), "跟进保护期已结束");
  assert.equal(label("product_reentry"), "未跟进线索按新规则重新分配");
  assert.equal(label("data_inconsistency"), "关键事实不一致，待总部治理");
  assert.equal(label("unknown_reason"), "原因待核实");
  assert.equal(label(null), "-");
});
