// Node-only behavior regression using minimal mock DOM + mocked fetch. NOT a visual browser test.
const assert=require('node:assert/strict'), fs=require('node:fs'), vm=require('node:vm'), path=require('node:path');
const html=fs.readFileSync(path.join(__dirname,'../web/index.html'),'utf8');
const js=html.match(/<script>([\s\S]*?)<\/script>/)[1];
const nodes={};
function el(id) {
  if (!nodes[id]) nodes[id]={id,innerHTML:'',textContent:'',className:'',value:'',disabled:false,options:[],style:{},querySelectorAll:()=>[],classList:{add(){},remove(){}}};
  return nodes[id];
}
const buttons=['replay','reset','ask','research-run','case-run','unit-run'].map(el);
const document={getElementById:el,querySelectorAll:s=>s.includes('button.primary')?buttons:[]};
const actors=[{id:'nisha',name:'Nisha',role:'Lead'},{id:'farah',name:'Farah',role:'Separate matter'}];
function dashboard(id='nisha') {
  return {actor:{actor_id:id,name:id==='nisha'?'Nisha':'Farah',matter:id==='nisha'?'A':'B'},actors,model:{provider:'offline',name:'deterministic-no-llm'},clock:'fixture',documents:[],memory:[],proposals:[],calendar:[],progress:0,receipts:[],outputs:[],windows:[]};
}
let release;let failActor=false;
const initialGate=new Promise(resolve=>release=resolve);
let calls=[];
async function fetch(url,options) {
  calls.push(url);
  await initialGate;
  const json=body=>({ok:true,json:async()=>body});
  if(url==='/api/dashboard')return json(dashboard());
  if(url==='/api/dashboard?actor=farah')return failActor?{ok:false,json:async()=>({error:'Injected scope switch failure'})}:json(dashboard('farah'));
  if(url==='/api/catalog')return json({research:[],cases:[],judgments:[],units:[]});
  if(url==='/api/results')return json({});
  if(url==='/api/reset')return json(dashboard(el('actor').value));
  if(url==='/api/replay')return json({completed:true,dashboard:{...dashboard(el('actor').value),progress:16}});
  throw Error('Unexpected request: '+url);
}
vm.runInNewContext(js,{document,fetch,console,encodeURIComponent,JSON,String,Error});
(async()=>{
  assert(buttons.every(x=>x.disabled));assert(el('actor').disabled);
  await el('replay').onclick();assert(!calls.includes('/api/replay'),'replay before initialization');
  release(); await new Promise(resolve=>setImmediate(resolve));
  assert(buttons.every(x=>!x.disabled));assert.equal(el('actor').value,'nisha');
  const panels=['ask-result','research-result','case-result','unit-result'];
  for(const id of panels)el(id).innerHTML='stale';
  el('ask-text').value='old question';await el('reset').onclick();
  for(const id of panels)assert.equal(el(id).innerHTML,'');
  assert.equal(el('ask-text').value,'');
  el('actor').value='farah';failActor=true;el('ask-result').innerHTML='stale';
  await el('actor').onchange();assert.equal(el('actor').value,'nisha');assert.equal(el('ask-result').innerHTML,'');
  failActor=false;el('actor').value='farah';await el('actor').onchange();assert.equal(el('matter-tag').textContent,'Matter B');
  console.log('PASS: initial lock, reset clears stale panels, failed actor switch restores prior role, successful switch renders new scope (mock DOM only).');
})().catch(err=>{console.error(err);process.exitCode=1});
