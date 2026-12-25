"""Execute the pinned upstream function hunks, not a minified prototype.

Only module boundaries (normalization, numeric validation, colorscale and
palette upload) are faked. The formatter and consumer bodies are real source.
This is semantic/allocation evidence, never a timing benchmark.
"""

import json
import subprocess

import tools.build_plotly_bundle as build


def _variants():
    patch = build.ROOT / "tools/plotly_bundle_patches/scalar-color-cache-v2.patch"
    files = {}
    current = None
    for line in patch.read_text().splitlines(keepends=True):
        if line.startswith("+++ b/"):
            current = line[6:].strip()
            files[current] = [[], []]
        elif current and line[:1] in (" ", "+", "-"):
            if line[0] != "+":
                files[current][0].append(line[1:])
            if line[0] != "-":
                files[current][1].append(line[1:])
    return [tuple("".join(files[path][i]) for path in (
        "src/lib/gl_format_color.js", "node_modules/regl-scatter2d/bundle.js"
    )) for i in (0, 1)]


HARNESS = r"""
const assert = require('node:assert/strict');
const variants = JSON.parse(process.argv[1]);
const realRequire = process.env.PLOTLY_SOURCE_MODULES ?
  require('node:module').createRequire(process.env.PLOTLY_SOURCE_MODULES + '/package.json') : null;
function formatter(source) {
  let calls = 0;
  // Declared module-boundary fake: deterministic RGBA and fresh ownership,
  // counting only actual normalization calls; no cache implementation here.
  function rgba(c) {
    calls++;
    if(realRequire) return realRequire('color-normalize')(c);
    if(Array.isArray(c)) return c.slice();
    if(typeof c === 'string' && /^#[0-9a-f]{6}$/i.test(c))
      return [1,3,5].map(i=>parseInt(c.slice(i,i+2),16)/255).concat(1);
    if(c === 'rgba(0,0,0,0)' || c === 'rgba(0, 0, 0, 0)') return [0,0,0,0];
    return [.2,.3,.4,.8];
  }
  const isNumeric = realRequire ? realRequire('fast-isnumeric') :
    x=>x !== null && x !== '' && !Array.isArray(x) && Number.isFinite(Number(x));
  const Colorscale = {extractOpts:c=>c,makeColorScaleFuncFromTrace:()=>x=>[x/10,.2,.3,.4]};
  const isArrayOrTypedArray = x=>Array.isArray(x)||ArrayBuffer.isView(x);
  const begin = source.indexOf('function calculateColor(');
  const end = source.indexOf('function parseColorScale(');
  const fn = new Function('rgba','isNumeric','Colorscale','isArrayOrTypedArray',
    'var colorDfltRgba=[.1,.2,.3,1], opacityDflt=1;\n'+source.slice(begin,end)+'return formatColor;')(
      rgba,isNumeric,Colorscale,isArrayOrTypedArray);
  return {fn, count:()=>calls};
}
function consumer(source) {
  let calls = 0, hashes = 0;
  const rgba = (c,t)=>{calls++; return realRequire ? realRequire('color-normalize')(c,t) :
    Uint8Array.from(c, x=>Math.floor(Math.max(0,Math.min(1,x))*255));};
  const colorId = c=>{hashes++; return realRequire ? realRequire('color-id')(c,false) : Array.from(c).join(',');};
  const start = source.indexOf('Scatter.prototype.updateColor = ');
  const end = source.indexOf('Scatter.prototype.updatePalette = ',start);
  const fn = new Function('rgba','colorId','Scatter',source.slice(start,end)+'return Scatter.prototype.updateColor;')(
    rgba,colorId,function Scatter(){});
  function run(colors) {
    const ctx={paletteIds:{},palette:[],maxColors:255,updatePalette:p=>{}};
    const idx=fn.call(ctx,colors);
    return {idx,palette:ctx.palette,tooManyColors:ctx.tooManyColors};
  }
  return {run,count:()=>calls,hashes:()=>hashes};
}
const original=formatter(variants[0][0]), patched=formatter(variants[1][0]);
function outcome(fn,c,o,n) {
  try {return {value:fn(c,o,n)};} catch(e) {return {error:[e.name,e.message]};}
}
const inputs = [[],[0,-0,1,.5,.5,.75], [1,.5], ['.5','-0','0','invalid',null,NaN,Infinity,-Infinity,-.1,1.1,undefined],
  new Float32Array([0,-0,.25,.5,1]),new Float64Array([.25,.75]),
  ...[64,65,257].map(n=>Array.from({length:n*2},(_,i)=>(i%n)/(n-1)))];
for(const color of ['#2186ab','#AbCdEf','rgba(0,0,0,0)','rgba(0, 0, 0, 0)',
  'rgba(0,0,0,0.5)','rgba(0, 0,0,0)','rgba(0,  0, 0, 0)','rgba(','red',42,'0.5',undefined,
  {_inputArray:'#2186ab'},['#ffffff','#112233'],[0,1,2]]) {
  for(const opacity of [...inputs, .5,'0.5',undefined]) {
    for(const colorscale of [undefined,'Viridis']) {
      const c={color,colorscale};
      const before=ArrayBuffer.isView(opacity)?Array.from(opacity):Array.isArray(opacity)?opacity.slice():opacity;
      assert.deepStrictEqual(outcome(patched.fn,c,opacity,opacity?.length || 8),
        outcome(original.fn,c,opacity,opacity?.length || 8));
      assert.deepStrictEqual(ArrayBuffer.isView(opacity)?Array.from(opacity):opacity,before);
    }
  }
}
for(const color of ['#2186ab','rgba(0,0,0,0)','rgba(0, 0, 0, 0)']) {
  const p=formatter(variants[1][0]), op=[0,-0,.5,.5,1,1,'0.5',NaN];
  const rows=p.fn({color},op,op.length);
  assert.equal(p.count(),1,'scalar normalization must occur once');
  assert.equal(rows[2],rows[3],'equal opacities must share an owned immutable tuple');
  assert(Object.isFrozen(rows[2]));
  assert(!Object.isFrozen(rows[1])); assert(Object.is(rows[1][3],-0));
  assert(!Object.isFrozen(rows[6]));
  assert.notEqual(rows[0],rows[1]);
  assert.notEqual(p.fn({color},[.5],1)[0],rows[2],'no cross-call cache');
  // Exact pinned open-symbol consumer statements: copy both rows before alpha write.
  const border=rows.slice(),fill=rows.slice();
  for(const i of [1,3,5]){border[i]=fill[i].slice();fill[i]=fill[i].slice();fill[i][3]=0;}
  assert.equal(rows[2][3],color.startsWith('rgba(')?0:.5);
  assert.notEqual(fill[3],rows[3]); assert.notEqual(border[3],fill[3]);
}
for(const color of ['#123456','rgba(0, 0, 0, 0)']) for(const n of [64,65,257]) {
  const p=formatter(variants[1][0]);
  const rows=p.fn({color},Array.from({length:n*2},(_,i)=>(i%n)/(n-1)),n*2);
  assert.equal(p.count(),1);
  assert.equal(new Set(rows).size,64+Math.max(0,n-64)*2,'bounded formatter tuple allocation');
  assert.equal(rows.filter(Object.isFrozen).length,128);
  const co=consumer(variants[0][1]),cp=consumer(variants[1][1]);
  assert.deepStrictEqual(cp.run(rows),co.run(rows));
  assert.equal(cp.count(),new Set(rows).size,'immutable tuple conversion reuse');
  assert.equal(cp.hashes(),cp.count());
}
for(const color of ['rgba(0,0,0,0.5)','rgba(0, 0,0,0)','rgba(0,  0, 0, 0)']) {
  const p=formatter(variants[1][0]);
  const rows=p.fn({color},Array(8).fill(.5),8);
  assert.equal(p.count(),8,'unrelated RGBA and whitespace retain original fallback');
  assert.equal(new Set(rows).size,8);
  assert(rows.every(row=>!Object.isFrozen(row)));
}
const frozen=Object.freeze([.1,.2,.3,.4]), mutable=[.1,.2,.3,.4];
let reads=0;const getter=Object.freeze(Object.defineProperty([.1,.2,.3,.4],'0',{get(){reads++;return reads/10;}}));
const unsupported=[mutable,getter,new Float32Array([.1,.2,.3,.4]),Object.freeze([NaN,.2,.3,.4]),Object.freeze([.1,.2,.3])];
for(const row of unsupported) {
  const p=consumer(variants[1][1]);p.run([row,row]);assert.equal(p.count(),2,'unsupported inputs retain per-row normalization');
}
const p=consumer(variants[1][1]),o=consumer(variants[0][1]);
assert.deepStrictEqual(p.run([frozen,frozen,mutable,mutable]),o.run([frozen,frozen,mutable,mutable]));
assert.deepStrictEqual(mutable,[.1,.2,.3,.4],'consumer must preserve mutable input');
assert.equal(p.count(),3);p.run([frozen,frozen]);assert.equal(p.count(),4,'per-call consumer cache');
function accessorTuple() {
  let reads=0;
  return Object.freeze(Object.defineProperty([.1,.2,.3,.4],'0',{get(){return ++reads/10;}}));
}
const gp=accessorTuple(),go=accessorTuple();
assert.deepStrictEqual(consumer(variants[1][1]).run([gp,gp]),consumer(variants[0][1]).run([go,go]));
const overflow=Array.from({length:65},(_,i)=>Object.freeze([i/64,.2,.3,.4]));
const full=consumer(variants[1][1]);full.run([...overflow,...overflow]);assert.equal(full.count(),66);
for(const colors of [[.1,.2,.3,.4],[[.1,.2,.3,.4]]]) assert.deepStrictEqual(
  consumer(variants[1][1]).run(colors),consumer(variants[0][1]).run(colors));
console.log(JSON.stringify({semantic:'equal',formatterBound:64,consumerBound:64,cardinalities:[64,65,257]}));
"""


def test_pinned_source_scalar_cache_semantics_and_allocation_bounds():
    result = subprocess.run(
        ["node", "-e", HARNESS, json.dumps(_variants())],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["semantic"] == "equal"
