"use strict";

const byId = (id) => document.getElementById(id);
const mapSelect = byId("map");
const objectSelect = byId("object");
const message = (value) => { byId("status").textContent = value; };
let draft = null;
let verified = null;
let lastValidated = null;
let revision = 0;

function invalidate() {
  revision += 1;
  verified = null;
  byId("export").disabled = true;
  byId("hash").textContent = "";
  return revision;
}

function selectedMap() {
  return draft.maps.find((entry) => entry.id === mapSelect.value);
}

function editableObjects(map) {
  return [
    {name:"出生点", data:map, fields:[["spawn_x", "横坐标 X"]]},
    ...map.platforms.slice(1).map((data, n) => ({
      name:"平台 " + (n + 1), data, fields:[["x1", "左边 X"], ["x2", "右边 X"], ["y", "高度 Y"]]
    })),
    ...map.ladders.map((data, n) => ({
      name:"梯子 " + (n + 1), data, fields:[["x", "左边 X"], ["y", "顶端 Y（底端固定在地面）"]],
      anchored:true
    })),
    ...map.portals.map((data) => ({
      name:"传送门 " + data.id + " → " + data.destination, data, fields:[["x", "左边 X"]]
    })),
    ...map.npcs.map((data) => ({name:"NPC " + data.id, data, fields:[["x", "左边 X"]]})),
    ...map.monster_x.map((x, n) => ({
      name:"怪物 " + (n + 1), data:map.monster_x, fields:[[n, "名义横坐标 X"]]
    }))
  ];
}

function paint() {
  const map = selectedMap();
  const canvas = byId("preview");
  const context = canvas.getContext("2d");
  context.clearRect(0, 0, canvas.width, canvas.height);
  function box(color, x, y, w, h) {
    if (![x, y, w, h].every(Number.isFinite)) return;
    context.fillStyle = color;
    context.fillRect(x, y, w, h);
  }
  for (const p of map.platforms) {
    if (p.x1 !== null && p.x2 !== null) box("#317b54", p.x1, p.y, p.x2 - p.x1, 3);
  }
  for (const ladder of map.ladders) box("#c07b25", ladder.x, ladder.y, ladder.w, ladder.h);
  for (const portal of map.portals) box("#997eb9", portal.x, portal.y, portal.w, portal.h);
  for (const npc of map.npcs) box("#795a49", npc.x, npc.y, npc.w, npc.h);
  for (const x of map.monster_x) box("#ae4544", x, draft.ground - 12, 10, 12);
  box("#247ea0", map.spawn_x, draft.ground - 22, 14, 22);
}

function showFields() {
  const object = editableObjects(selectedMap())[Number(objectSelect.value)];
  const fields = byId("fields");
  fields.replaceChildren();
  for (const [key, labelText] of object.fields) {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = "number";
    input.step = "1";
    input.value = object.data[key] ?? "";
    label.append(labelText, input);
    input.addEventListener("input", () => {
      const value = Number.isFinite(input.valueAsNumber) ? input.valueAsNumber : null;
      object.data[key] = value;
      if (object.anchored && key === "y") object.data.h = value === null ? null : draft.ground - value;
      invalidate();
      byId("restore").disabled = false;
      message("坐标已修改，等待校验。");
      paint();
    });
    fields.append(label);
  }
}

function showMap() {
  const map = selectedMap();
  objectSelect.replaceChildren(...editableObjects(map).map((obj, n) => new Option(obj.name, n)));
  byId("map-summary").textContent = draft.id + " · v" + draft.version + " · " + draft.route.join(" → ");
  showFields();
  paint();
}

function enableExport(manifest) {
  verified = manifest;
  byId("restore").disabled = true;
  byId("export").disabled = false;
  byId("hash").textContent = "地图内容 SHA-256 " + manifest.content_sha256;
}

async function verify(body, replace) {
  const token = invalidate();
  message("正在校验地图包…");
  try {
    const response = body === null
      ? await fetch("/api/map-studio/example")
      : await fetch("/api/map-studio/validate", {
          method:"POST", headers:{"Content-Type":"application/json"}, body
        });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || "HTTP " + response.status);
    }
    const manifest = await response.json();
    if (token !== revision) return;
    if (replace) {
      draft = structuredClone(manifest.content);
      mapSelect.replaceChildren(...draft.route.map((id) => new Option(id, id)));
      byId("controls").disabled = false;
      showMap();
    }
    lastValidated = manifest;
    enableExport(manifest);
    message("结构校验通过，可导出 " + manifest.content.maps.length + " 张合成地图。");
  } catch (error) {
    if (token === revision) message("校验失败：" + error.message);
  }
}

mapSelect.addEventListener("change", showMap);
objectSelect.addEventListener("change", showFields);
byId("example").addEventListener("click", () => verify(null, true));
byId("import").addEventListener("change", (event) => {
  const file = event.target.files[0];
  event.target.value = "";
  if (!file) return;
  if (file.size > 128 * 1024) {
    invalidate();
    message("导入失败：地图包超过 128 KiB。");
    return;
  }
  // Send original bytes: JSON.parse before the strict decoder would discard duplicate keys.
  verify(file, true);
});
byId("validate").addEventListener("click", () => verify(JSON.stringify(draft), false));
byId("restore").addEventListener("click", () => {
  if (!lastValidated) return;
  invalidate();
  draft = structuredClone(lastValidated.content);
  enableExport(lastValidated);
  showFields();
  paint();
  message("已恢复上次校验通过的全部地图坐标，可导出。");
});
byId("export").addEventListener("click", () => {
  if (!verified) return;
  const content = verified.content;
  const blob = new Blob([JSON.stringify(content)], {type:"application/json"});
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = content.id + "-" + content.version + ".json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});
