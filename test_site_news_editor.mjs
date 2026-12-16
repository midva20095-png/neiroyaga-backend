// News-only client contract regression. No real requests, credentials, DOM or DB.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';
import vm from 'node:vm';
const source=readFileSync(new URL('./admin_panel.html',import.meta.url),'utf8');
const start=source.indexOf('  function newsPage(){'),end=source.indexOf('\n  function ',start+20);
assert.ok(start>=0&&end>start);
const news=source.slice(start,end);
new vm.Script(news);
const extract=(a,b)=>{const i=news.indexOf(a),j=news.indexOf(b,i+1);assert.ok(i>=0&&j>i);return news.slice(i,j)};
test('cover filter uses both publication and attachment state',()=>{
 const nodes={newsSearch:{value:''},newsFilter:{value:'published'},newsCoverFilter:{value:'missing'}};
 const items=[{title:'No cover',category:'News',body:'text',visible:true,cover_size:0},{title:'Cover',category:'News',body:'text',visible:true,cover_size:100},{title:'Hidden',category:'News',body:'text',visible:false,cover_size:0}];
 const filter=extract('var coverFilter=','\n      list.replaceChildren()');
 const result=vm.runInNewContext('(function(){var q="",filter=el("newsFilter").value;'+filter+';return found.map(x=>x.title)})()',{el:id=>nodes[id],items});
 assert.deepEqual(Array.from(result),['No cover']);
});
test('selected file is not cleared if server fails to confirm stored image',async()=>{
 const file={type:'image/png'},node={value:'selected'},selected={id:'test-news',version:1,cover_size:0};
 const ctx=vm.createContext({selected,el:()=>node,fetch:async()=>({ok:true,status:200,json:async()=>({ok:true,item:{id:'test-news',version:2,cover_size:0}})}),T:'fixture',alive:()=>true,coverState:()=>{},previewCover:()=>{}});
 vm.runInContext(extract('async function uploadCover(','    async function save('),ctx);
 await assert.rejects(ctx.uploadCover(file,false),/не подтвердил/);assert.equal(node.value,'selected');assert.equal(ctx.selected.version,1);
 ctx.fetch=async()=>({ok:true,status:200,json:async()=>({ok:true,item:{id:'test-news',version:2,cover_size:128}})});
 await ctx.uploadCover(file,false);assert.equal(node.value,'');assert.equal(ctx.selected.cover_size,128);
});
test('publish with no attached or selected cover requires explicit confirmation',()=>{
 const handler=extract("el('newsPublish').onclick=function()",";el('newsHide').onclick")+';';
 let published=0,confirmations=0;const button={},file={files:[]};
 const ctx=vm.createContext({busy:false,selected:null,el:id=>id==='newsFile'?file:button,window:{confirm:()=>{confirmations++;return false}},save:()=>published++});
 vm.runInContext(handler,ctx);button.onclick();assert.equal(published,0);assert.equal(confirmations,1);
 file.files=[{}];button.onclick();assert.equal(published,1);assert.equal(confirmations,1);
 file.files=[];ctx.selected={cover_size:100};button.onclick();assert.equal(published,2);
});
