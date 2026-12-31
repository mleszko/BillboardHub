import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";
import ts from "typescript";
import { z } from "zod";

const source = readFileSync(
  new URL("./AddressGeocodingPanel.tsx", import.meta.url),
  "utf8",
).replace("import.meta.env.VITE_BACKEND_URL", '"/api"');
const compiled = ts.transpileModule(source, {
  compilerOptions: {
    module: ts.ModuleKind.CommonJS,
    jsx: ts.JsxEmit.ReactJSX,
    target: ts.ScriptTarget.ES2022,
  },
}).outputText;
const tick = () => new Promise((resolve) => setImmediate(resolve));

function harness() {
  const slots = [];
  let cursor = 0;
  let tree;
  const requests = [];
  const responses = [];
  const saved = [];
  const context = {
    exports: {},
    require(name) {
      if (name === "react")
        return {
          useState(initial) {
            const index = cursor++;
            if (!(index in slots)) slots[index] = initial;
            return [slots[index], (value) => (slots[index] = value)];
          },
        };
      if (name === "react/jsx-runtime")
        return {
          jsx: (type, props) => ({ type, props }),
          jsxs: (type, props) => ({ type, props }),
        };
      if (name === "zod") return { z };
      if (name === "@/hooks/use-org-membership")
        return { useOrgMembership: () => ({ status: "member", canWrite: true }) };
      if (name === "@/lib/demo") return { isDemoMode: () => false };
      if (name === "@/lib/backend-auth") return { getBackendAuthHeadersOrThrow: async () => ({}) };
      if (name === "@/lib/api-errors")
        return { apiErrorMessage: async (response) => response.message };
      return new Proxy({}, { get: (_, key) => key });
    },
    fetch: async (url, options) => {
      requests.push({ url, ...options });
      return responses.shift();
    },
  };
  vm.runInNewContext(compiled, context);
  const props = {
    contractId: "contract-1",
    city: "Pisz",
    address: "Testowa 1",
    onSaved: (value) => saved.push(value),
  };
  function render() {
    cursor = 0;
    tree = context.exports.AddressGeocodingPanel(props);
  }
  function nodes(node = tree) {
    if (!node || typeof node !== "object") return [];
    return [
      node,
      ...[node.props?.children]
        .flat(Infinity)
        .filter((child) => child != null)
        .flatMap((child) => nodes(child)),
    ];
  }
  function button(label) {
    return nodes().find(
      (node) => node.type === "Button" && [node.props.children].flat(Infinity).includes(label),
    );
  }
  async function click(label) {
    button(label).props.onClick();
    await tick();
    render();
  }
  function check(index, value = true) {
    nodes()
      .filter((node) => node.type === "Checkbox")
      [index].props.onCheckedChange(value);
    render();
  }
  render();
  return { requests, responses, saved, render, nodes, button, click, check };
}

test("requires explicit consent before sending the address", async () => {
  const h = harness();
  assert.equal(h.button("Wyszukaj adres").props.disabled, true);
  await h.click("Wyszukaj adres");
  assert.equal(h.requests.length, 0);
});

test("requires location confirmation and saves the corrected point", async () => {
  const h = harness();
  h.responses.push({
    ok: true,
    json: async () => ({
      city: "Pisz",
      address: "Testowa 1",
      candidates: [{ latitude: 53.6, longitude: 21.8, label: "Testowa 1, Pisz" }],
    }),
  });
  h.check(0);
  await h.click("Wyszukaj adres");
  assert.equal(h.requests[0].url, "/api/contracts/contract-1/geocode");
  assert.deepEqual(JSON.parse(h.requests[0].body), { consent: true });
  assert.equal(h.button("Zapisz współrzędne").props.disabled, true);
  h.nodes()
    .filter((node) => node.type === "Input")[0]
    .props.onChange({ target: { value: "53,61" } });
  h.render();
  h.check(1);
  h.responses.push({ ok: true, json: async () => ({ latitude: 53.61, longitude: 21.8 }) });
  await h.click("Zapisz współrzędne");
  assert.equal(h.requests[1].url, "/api/contracts/contract-1/geocode/confirm");
  assert.deepEqual(JSON.parse(h.requests[1].body), {
    city: "Pisz",
    address: "Testowa 1",
    latitude: 53.61,
    longitude: 21.8,
  });
  assert.deepEqual(JSON.parse(JSON.stringify(h.saved)), [{ lat: 53.61, lng: 21.8 }]);
});

test("shows provider errors without treating them as successful searches", async () => {
  const h = harness();
  h.responses.push({ ok: false, message: "Spróbuj ponownie później." });
  h.check(0);
  await h.click("Wyszukaj adres");
  assert.equal(
    h.nodes().find((node) => node.props?.role === "alert").props.children,
    "Spróbuj ponownie później.",
  );
  assert.equal(h.button("Zapisz współrzędne"), undefined);
});

test("editing a confirmed point requires confirming it again", async () => {
  const h = harness();
  h.responses.push({
    ok: true,
    json: async () => ({
      city: "Pisz",
      address: "Testowa 1",
      candidates: [{ latitude: 53.6, longitude: 21.8, label: "Testowa 1, Pisz" }],
    }),
  });
  h.check(0);
  await h.click("Wyszukaj adres");
  h.check(1);
  assert.equal(h.button("Zapisz współrzędne").props.disabled, false);
  h.nodes()
    .filter((node) => node.type === "Input")[1]
    .props.onChange({ target: { value: "21.9" } });
  h.render();
  assert.equal(h.button("Zapisz współrzędne").props.disabled, true);
});
