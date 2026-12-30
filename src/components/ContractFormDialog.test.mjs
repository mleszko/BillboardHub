import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";
import ts from "typescript";

// Exercise the component's handlers with lightweight hooks/UI mocks, without a DOM dependency.
const compiled = ts.transpileModule(
  readFileSync(new URL("./ContractFormDialog.tsx", import.meta.url), "utf8"),
  {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.ReactJSX,
      target: ts.ScriptTarget.ES2022,
    },
  },
).outputText;

const ok = (id = "created-1") => ({
  ok: true,
  json: async () => ({ id }),
});
const failure = { ok: false, text: async () => "request failed" };
const tick = () => new Promise((resolve) => setImmediate(resolve));
function deferred() {
  let resolve;
  const promise = new Promise((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

function harness(overrides = {}) {
  const slots = [];
  let cursor = 0;
  let dirty = false;
  let effects = [];
  let tree;
  const requests = [];
  const imported = [];
  const saved = [];
  const closed = [];
  const responses = [];
  const hookEffect = (effect, deps) => {
    const index = cursor++;
    const previous = slots[index];
    if (!previous || deps.some((value, i) => value !== previous.deps[i])) {
      effects.push(() => {
        previous?.cleanup?.();
        slots[index] = { deps, cleanup: effect() };
      });
    }
  };
  const hooks = {
    useState(initial) {
      const index = cursor++;
      if (!(index in slots)) slots[index] = initial;
      return [
        slots[index],
        (value) => {
          slots[index] = typeof value === "function" ? value(slots[index]) : value;
          dirty = true;
        },
      ];
    },
    useRef(initial) {
      const index = cursor++;
      if (!(index in slots)) slots[index] = { current: initial };
      return slots[index];
    },
    useEffect: hookEffect,
    useLayoutEffect: hookEffect,
  };
  const exports = {};
  const context = {
    exports,
    require(name) {
      if (name === "react") return hooks;
      if (name === "react/jsx-runtime")
        return {
          jsx: (type, props) => ({ type, props }),
          jsxs: (type, props) => ({ type, props }),
        };
      if (name === "@/lib/backend-auth") return { getBackendAuthHeaders: () => context.auth() };
      if (name === "@/lib/data-store")
        return {
          appendImported: (rows) => imported.push(["append", rows]),
          updateImported: (...args) => imported.push(["update", ...args]),
        };
      return new Proxy({}, { get: (_, key) => key });
    },
    auth: async () => ({}),
    fetch: async (url, options) => {
      requests.push({ url, ...options });
      return await (responses.shift() ?? ok());
    },
    URL: { createObjectURL: () => "blob:preview", revokeObjectURL() {} },
    Image: class {
      naturalWidth = 100;
      naturalHeight = 100;
      set src(_) {
        this.onload();
      }
    },
    document: {
      createElement: () => ({
        getContext: () => ({ clearRect() {}, drawImage() {} }),
        toBlob: (callback) => callback(new Blob(["photo"])),
      }),
    },
    File,
    Blob,
    FormData,
    crypto,
  };
  vm.runInNewContext(compiled, context);
  const props = {
    open: true,
    mode: "create",
    demo: false,
    apiBaseUrl: "/api",
    initial: null,
    onSaved: () => saved.push(true),
    onOpenChange: (open) => closed.push(open),
    ...overrides,
  };
  if (props.initial) {
    props.initial = { ...exports.emptyContractForm(), ...props.initial };
  }
  function render(changes = {}) {
    Object.assign(props, changes);
    do {
      dirty = false;
      cursor = 0;
      effects = [];
      tree = exports.ContractFormDialog(props);
      effects.forEach((effect) => effect());
    } while (dirty);
    return tree;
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
  function field(id, value) {
    nodes()
      .find((node) => node.props?.id === id)
      .props.onChange({ target: { value, files: value ? [value] : [] } });
    render();
  }
  const error = () =>
    nodes().find((node) => node.type === "p" && node.props.className?.includes("destructive"))
      ?.props.children;
  function start() {
    nodes()
      .filter((node) => node.type === "Button")
      .at(-1)
      .props.onClick();
    render();
  }
  async function submit() {
    start();
    await tick();
    render();
  }
  render();
  field("cf-advertiser", "Client");
  field("cf-end", "2027-12-31");
  return {
    props,
    context,
    responses,
    requests,
    imported,
    saved,
    closed,
    render,
    nodes,
    field,
    error,
    start,
    submit,
    unmount: () => slots.forEach((slot) => slot?.cleanup?.()),
  };
}

test("successful creation with a photo sends one create and uploads to its ID", async () => {
  const h = harness();
  h.field("cf-photo", new File(["photo"], "photo.png"));
  await h.submit();
  assert.deepEqual(
    h.requests.map((r) => [r.method, r.url]),
    [
      ["POST", "/api/contracts"],
      ["POST", "/api/contracts/created-1/photo"],
    ],
  );
  assert.equal(h.saved.length, 1);
  assert.deepEqual(h.closed, [false]);
});

test("photo failure retains ID; retry PATCHes current data then uploads, without another create", async () => {
  const h = harness();
  h.field("cf-photo", new File(["photo"], "photo.png"));
  h.responses.push(ok(), failure);
  await h.submit();
  assert.match(h.error(), /Dane umowy zostały zapisane.*zdjęcia/);
  assert.equal(h.saved.length, 0);
  assert.equal(h.closed.length, 0);
  h.field("cf-advertiser", "Changed");
  h.field("cf-city", "");
  await h.submit();
  assert.deepEqual(
    h.requests.map((r) => [r.method, r.url]),
    [
      ["POST", "/api/contracts"],
      ["POST", "/api/contracts/created-1/photo"],
      ["PATCH", "/api/contracts/created-1"],
      ["POST", "/api/contracts/created-1/photo"],
    ],
  );
  assert.equal(JSON.parse(h.requests[2].body).advertiser_name, "Changed");
  assert.equal(JSON.parse(h.requests[2].body).city, null);
  assert.equal(h.saved.length, 1);
  assert.deepEqual(h.closed, [false]);
});

test("local photo failure is partial success; clearing photo still retries with PATCH", async () => {
  const h = harness();
  h.field("cf-photo", new File([new Uint8Array(12_000_001)], "large.png"));
  await h.submit();
  assert.match(h.error(), /Dane umowy zostały zapisane.*12MB/);
  h.field("cf-photo", null);
  await h.submit();
  assert.deepEqual(
    h.requests.map((r) => r.method),
    ["POST", "PATCH"],
  );
  assert.equal(h.saved.length, 1);
});

test("failed retry PATCH does not upload or lose the created ID", async () => {
  const h = harness();
  h.field("cf-photo", new File(["photo"], "photo.png"));
  h.responses.push(ok(), failure);
  await h.submit();
  h.responses.push(failure);
  await h.submit();
  assert.match(h.error(), /Umowa została wcześniej utworzona.*Zdjęcie nie zostało przesłane/);
  await h.submit();
  assert.deepEqual(
    h.requests.map((r) => r.method),
    ["POST", "POST", "PATCH", "PATCH", "POST"],
  );
});

test("failed create can retry POST normally", async () => {
  const h = harness();
  h.responses.push(failure);
  await h.submit();
  assert.equal(h.error(), "request failed");
  await h.submit();
  assert.deepEqual(
    h.requests.map((r) => r.method),
    ["POST", "POST"],
  );
});

for (const [name, response] of [
  ["missing", { ok: true, json: async () => ({}) }],
  ["blank", ok(" ")],
  ["non-string", ok(42)],
  ["null body", { ok: true, json: async () => null }],
  [
    "invalid JSON",
    {
      ok: true,
      json: async () => {
        throw new Error("invalid JSON");
      },
    },
  ],
]) {
  test(`successful create with unknown ID blocks duplicate POST (${name})`, async () => {
    const h = harness();
    h.field("cf-photo", new File(["photo"], "photo.png"));
    h.responses.push(response);
    await h.submit();
    assert.match(h.error(), /Umowa została utworzona.*ID/);
    await h.submit();
    assert.equal(h.requests.length, 1);
    assert.equal(h.saved.length, 0);
    assert.equal(h.closed.length, 0);
  });
}

for (const stage of ["auth", "create", "photo"]) {
  test(`closing/changing form during ${stage} ignores old completion`, async () => {
    const h = harness();
    const pending = deferred();
    if (stage === "auth") h.context.auth = () => pending.promise;
    if (stage === "create") h.responses.push(pending.promise);
    if (stage === "photo") {
      h.field("cf-photo", new File(["photo"], "photo.png"));
      h.responses.push(ok(), pending.promise);
    }
    h.start();
    await tick();
    h.render().props.onOpenChange(false);
    h.render({ open: false });
    h.render({ open: true });
    h.field("cf-advertiser", "New client");
    h.field("cf-end", "2028-12-31");
    h.context.auth = async () => ({});
    const current = deferred();
    h.responses.push(current.promise);
    h.start();
    await tick();
    pending.resolve(stage === "auth" ? {} : failure);
    await tick();
    h.render();
    assert.equal(h.error(), undefined);
    assert.equal(h.saved.length, 0);
    assert.equal(
      h
        .nodes()
        .filter((n) => n.type === "Button")
        .at(-1).props.disabled,
      true,
    );
    current.resolve(ok("new-id"));
    await tick();
    h.render();
    assert.equal(h.requests.at(-1).method, "POST");
    assert.equal(h.saved.length, 1);
    assert.deepEqual(h.closed, [false, false]);
  });
}

test("edit keeps its ID for PATCH and photo deletion; demo stays local", async () => {
  const h = harness({ mode: "edit", initial: { id: "existing", photo_url: "photo" } });
  h.nodes()
    .find((n) => n.type === "Checkbox" && n.props.checked === false && !n.props.id)
    .props.onCheckedChange(true);
  h.render();
  h.responses.push(ok("existing"), ok());
  await h.submit();
  assert.deepEqual(
    h.requests.map((r) => [r.method, r.url]),
    [
      ["PATCH", "/api/contracts/existing"],
      ["DELETE", "/api/contracts/existing/photo"],
    ],
  );
  for (const mode of ["create", "edit"]) {
    const demo = harness({
      demo: true,
      mode,
      initial: mode === "edit" ? { id: "existing" } : null,
    });
    await demo.submit();
    assert.equal(demo.requests.length, 0);
    assert.equal(demo.imported[0][0], mode === "edit" ? "update" : "append");
  }
});

test("new independent form resets a partially created ID and photo", async () => {
  const h = harness();
  h.field("cf-photo", new File(["photo"], "photo.png"));
  h.responses.push(ok(), failure);
  await h.submit();
  h.render({ open: false });
  h.render({ open: true });
  h.field("cf-advertiser", "Independent client");
  h.field("cf-end", "2028-12-31");
  await h.submit();
  assert.deepEqual(
    h.requests.map((r) => r.method),
    ["POST", "POST", "POST"],
  );
  assert.equal(h.error(), undefined);
});

for (const change of ["initial", "mode", "unmount"]) {
  test(`${change} during PATCH ignores old result and resets busy`, async () => {
    const h = harness({ mode: "edit", initial: { id: "first" } });
    const pending = deferred();
    h.responses.push(pending.promise);
    h.start();
    await tick();
    if (change === "unmount") h.unmount();
    else
      h.render(
        change === "initial"
          ? { initial: { ...h.props.initial, id: "second" } }
          : { mode: "create", initial: null },
      );
    pending.resolve(ok("first"));
    await tick();
    assert.equal(h.saved.length, 0);
    assert.equal(h.closed.length, 0);
    if (change !== "unmount") {
      h.render();
      assert.equal(
        h
          .nodes()
          .filter((n) => n.type === "Button")
          .at(-1).props.disabled,
        false,
      );
      h.field("cf-advertiser", "New client");
      h.field("cf-end", "2028-12-31");
      await h.submit();
      assert.equal(
        h.requests.at(-1).url,
        change === "initial" ? "/api/contracts/second" : "/api/contracts",
      );
    }
  });
}

test("double submit while authentication is pending sends only one POST", async () => {
  const h = harness();
  const pending = deferred();
  h.context.auth = () => pending.promise;
  h.start();
  h.start();
  pending.resolve({});
  await tick();
  assert.equal(h.requests.length, 1);
});
