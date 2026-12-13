// A bounded local image matcher, exercised only on generated pixel fixtures.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {join} from "node:path";
import vm from "node:vm";

const file = join(process.argv[2] || ".", "src/maple_vision/resources/workbench/visual-anchor.js");
const browser = {window:{}};
vm.runInNewContext(readFileSync(file,"utf8"),browser);
const {learn,find} = browser.window.MapleVisualAnchor;
const cases = [];
function check(name, test) {
  test();
  cases.push(name);
}

function frame(width=320,height=192,bg=[27,25,48]) {
  const data = new Uint8ClampedArray(4*width*height);
  for (let i = 0; i < data.length; i += 4) {
    data[i]=bg[0]; data[i+1]=bg[1]; data[i+2]=bg[2]; data[i+3]=255;
  }
  return {width,height,data};
}

function paint(image,x,y,width,height,color) {
  assert.ok(x >= 0 && y >= 0 && x+width <= image.width && y+height <= image.height);
  for (let row=y; row<y+height; row++) {
    for (let col=x; col<x+width; col++) {
      image.data.set(color,4*(row*image.width+col));
    }
  }
  return image;
}

const body = {x:24,y:146,width:14,height:22};
function sprite(image,x=24,y=146,color=[59,221,255]) {
  paint(image,x,y,14,22,color);
  return paint(image,x+10,y+4,2,2,[245,250,255]);
}
function success(result) {
  assert.equal(result.ok,true,result.reason);
  assert.ok(!("reason" in result));
  return result;
}
function matched(result,expected) {
  success(result);
  assert.deepEqual({...result.rect},{...expected});
  assert.ok(result.score >= 0 && result.score <= 1);
  return result.rect;
}
function unknown(result) {
  assert.equal(result.ok,false);
  assert.match(result.reason,/[\u4e00-\u9fff]/u);
  assert.deepEqual(Object.keys(result).sort(),["ok","reason"]);
}

const sample = sprite(frame());
const profile = success(learn(sample,body)).profile;
check("bounded translation follows the previous position and repeats still frames",()=>{
  let box = body;
  for (const x of [24,28,28,33,38,42,46,51,56,60,64,69,74,78,82,87,87]) {
    const image = sprite(frame(),x);
    const detection = find(image,profile,box);
    box = matched(detection,{...body,x});
    assert.equal(detection.score,1);
  }
  unknown(find(sprite(frame(),87),profile,body));
  matched(find(sprite(frame(),0,170),profile,body),{...body,x:0,y:170});
});

check("competing patterns, missing feature, occlusion and abrupt jump produce no location",()=>{
  const twins = sprite(sprite(frame()),50);
  unknown(learn(twins,body));
  unknown(find(twins,profile,body));
  unknown(find(sprite(sprite(frame()),52,146,[67,210,253]),profile,body));
  unknown(find(paint(frame(),24,146,14,22,[59,221,255]),profile,body));
  unknown(find(paint(sprite(frame()),24,158,14,10,[12,26,82]),profile,body));
  unknown(find(frame(),profile,body));
  unknown(find(sprite(frame(),61),profile,body));
  const faint = sprite(frame(),26);
  faint.data[4*(159*320+29)+3] = 241;
  unknown(find(faint,profile,body));
});

check("changing background and a translated text-like detail with color noise",()=>{
  const label = {x:78,y:82,width:53,height:16};
  function draw(x,y,step) {
    const image = frame(320,192,[22+step,31+step,47+step]);
    for (let i=0; i<7; i++) {
      const left = x+i*7+2;
      const ink = [234-step,197+step,136+step];
      paint(image,left,y+3,2,10,ink);
      paint(image,left,y+3+(i%4),5,2,ink);
      if (i%2) paint(image,left+3,y+6,2,7,ink);
    }
    return image;
  }
  const source = draw(78,82,0);
  const saved = success(learn(source,label)).profile;
  matched(find(draw(103,59,9),saved,label),{...label,x:103,y:59});
  const changed = draw(103,59,9);
  paint(changed,103,59,26,16,[27,38,45]);
  unknown(find(changed,saved,label));
});

check("constant area, shallow gradients, one straight edge and empty input fail closed",()=>{
  unknown(learn(frame(),body));
  const weak = paint(frame(),24,146,10,15,[32,34,52]);
  unknown(learn(weak,body));
  unknown(learn(paint(frame(),24,146,7,22,[225,244,110]),body));
  const badAlpha = sprite(frame());
  badAlpha.data[4*(146*320+24)+3] = 0;
  unknown(learn(badAlpha,body));
  for (const bad of [null,{}, {width:320,height:192,data:[]},
        {...sample,data:new Int8Array(sample.data)}, {...sample,data:sample.data.subarray(1)}]) {
    unknown(learn(bad,body));
    unknown(find(bad,profile,body));
  }
});

check("fixed, opaque template, no retained image reference or source mutation",()=>{
  const first = sprite(frame()), second = sprite(frame(),30), rect = {...body};
  const before = first.data.slice(), after = second.data.slice();
  const chosen = success(learn(first,rect)).profile;
  assert.ok(Object.isFrozen(chosen) && Object.isFrozen(chosen.rect));
  assert.deepEqual(first.data,before);
  rect.x=0;
  first.data.fill(0);
  matched(find(second,chosen,body),{...body,x:30});
  assert.deepEqual(second.data,after);
  assert.deepEqual({...chosen.rect},body);
  unknown(find(second,JSON.parse(JSON.stringify(chosen)),body));
  unknown(find(second,null,body));
});

check("bounds, template dimensions and camera size must agree",()=>{
  for (const box of [null,{}, {...body,x:-1}, {...body,x:312}, {...body,width:7},
        {...body,height:7}, {...body,width:193}, {...body,x:NaN}, {...body,y:1.5},
        {...body,height:Infinity}, {x:0,y:0,width:192,height:192}]) {
    unknown(learn(sample,box));
    unknown(find(sample,profile,box));
  }
  unknown(find(sample,profile,{...body,width:16}));
  unknown(find(sprite(frame(321,192)),profile,body));
  const hd = frame(1920,1080);
  const box = {x:960,y:520,width:96,height:54};
  paint(hd,970,536,32,20,[80,183,231]);
  paint(hd,1006,532,34,18,[229,85,103]);
  const anchor = success(learn(hd,box)).profile;
  matched(find(hd,anchor,box),box);
});
console.log(JSON.stringify({scope:"visual_anchor_generated_patterns",cases,passed:cases.length},null,2));
