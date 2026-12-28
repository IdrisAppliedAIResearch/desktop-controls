const {APP,SETTINGS}=require('./under-test.cjs');
const fs=require('fs'),vm=require('vm'),assert=require('assert/strict');
const {document:dom}=require('linkedom').parseHTML('<html><body></body></html>');
function node(tag){return {scrollLeft:0,scrollTop:0,getBoundingClientRect(){return {left:0,top:0}},style:{},clientWidth:300,focus(){},getAttribute(k){return this.attrs[k]},tag,textContent:'',value:'',hidden:false,children:[],attrs:{},events:{},classList:{toggle(){}},setAttribute(k,v){this.attrs[k]=v},removeAttribute(k){delete this.attrs[k]},append(...children){this.children.push(...children)},replaceChildren(...children){this.children=children},addEventListener(k,f){this.events[k]=f},scrollIntoView(){},click(){this.onclick?.()}};}
const html=fs.readFileSync(APP+'/phone-control.html','utf8');
const elements=Object.fromEntries([...html.matchAll(/id="([^"]+)"/g)].map(m=>[m[1],node('div')]));elements['artifact-root'].value='downloads';
let kind='text',fail=false,requests=[],fileName='A <script>name</script>.txt';
const ctx=vm.createContext({SETTINGS,atob,URL,closeArtifactPDF(){},openArtifactPDF(){},scheduleArtifactPDF(){},document:{createElement:tag=>dom.createElement(tag),addEventListener(){},createTextNode(text){const n=node('#text');n.textContent=text;return n}},$:id=>elements[id],metricNode:(tag,text,css)=>{const n=node(tag);n.textContent=text;n.className=css;return n},showView(){},sessionStorage:{getItem(){return null}},URLSearchParams,setTimeout(){},clearTimeout(){},console,fetch:async(url,options={})=>{
 requests.push({url,options});
 if(url==='/api/status')return {ok:true,json:async()=>({csrf:'test'})};
 if(url==='/api/artifacts/select')return {ok:!fail,json:async()=>fail?{error:'File not found.'}:{id:'token',kind,name:fileName,size:50,modified:1,note:''}};
 if(url.startsWith('/api/artifacts/preview'))return {ok:true,json:async()=>({kind:'text',text:'<script>do not execute</script>',note:'Text preview',truncated:false})};
 return {ok:true,json:async()=>({path:'',location:'Downloads',entries:[{name:'Folder',path:'Folder',directory:true,modified:1},{name:'hello.txt',path:'hello.txt',directory:false,size:5,modified:1}],total:2,more:false})};
}});
async function run(){
 vm.runInContext(fs.readFileSync(APP+'/phone-artifacts.js','utf8'),ctx);

 const mockMetric=ctx.metricNode,mockDocument=ctx.document;ctx.document=dom;ctx.metricNode=(tag,text,css)=>{const n=dom.createElement(tag);if(text!==undefined)n.textContent=text;if(css)n.className=css;return n};
 const rendered=vm.runInContext('renderArtifactMarkdown('+JSON.stringify('# Heading\n\n**Bold** and *italic*.\n\n- First\n- Second\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n```js\n<script>literal</script>\n```\n\n<script>alert(1)</script>\n\n[bad](javascript:alert(1)) [good](https://example.com)')+')',ctx);
 for(const tag of ['h1','strong','em','ul','li','table','pre','code'])assert.ok(rendered.querySelector(tag),tag);
 assert.equal(rendered.querySelector('script'),null);
 assert.ok([...rendered.querySelectorAll('[href]')].every(n=>n.getAttribute('href').startsWith('https://')));
 assert.equal(rendered.querySelector('a').getAttribute('rel'),'noopener noreferrer');
 const malicious='<p align="center" onclick="bad()"><a href="https://example.com"><img src="https://img.shields.io/badge/My-Sample--10M%20Dataset-yellow" onerror="bad()"></a></p><script>bad()</script><iframe src="https://example.com"></iframe><svg onload="bad()"></svg><a href="javascript:bad()">bad</a><details><summary>More</summary>Details</details>\n\n```html\n<p>literal</p>\n```';
 const safe=vm.runInContext('renderArtifactMarkdown('+JSON.stringify(malicious)+')',ctx);
 assert.equal(safe.querySelector('.markdown-badge').textContent,'My Sample-10M Dataset');
 assert.ok(safe.querySelector('.markdown-align-center'));
 assert.equal(safe.querySelectorAll('script,iframe,svg,img,[onclick],[onerror],[src],[style]').length,0);
 assert.equal(safe.querySelectorAll('a[href]').length,1);
 assert.match(safe.querySelector('pre code').textContent,/<p>literal<\/p>/);
 assert.ok(safe.querySelector('details summary'));
 const readme='<p align="center">\n'+['Project Website','Paper','Dataset','License'].map(name=>`<a href="https://example.com"><img src="https://img.shields.io/badge/${encodeURIComponent(name)}-blue" alt="${name}"></a>`).join('\n')+'\n</p>\n\n# A sample\n\nText.\n';
 const actual=vm.runInContext('renderArtifactMarkdown('+JSON.stringify(readme)+')',ctx);
 assert.equal(actual.querySelectorAll('.markdown-badge').length,4);assert.ok(actual.querySelector('.markdown-badge').textContent.includes('Project Website'));
 assert.ok(!actual.textContent.includes('<p align='));
 ctx.metricNode=mockMetric;ctx.document=mockDocument;
 await vm.runInContext('loadArtifacts()',ctx);assert.equal(elements['artifact-list'].children.length,2);assert.equal(elements['artifact-up'].disabled,true);
 await vm.runInContext("selectArtifact({root:'downloads',path:'hello.txt'})",ctx);
 assert.equal(elements['artifact-content'].children[0].tag,'pre');assert.equal(elements['artifact-content'].children[0].textContent,'<script>do not execute</script>');assert.match(elements['artifact-download'].href,/download=1/);assert.equal(elements['artifact-name'].innerHTML,undefined);


 const touch=(distance)=>({touches:[{clientX:0,clientY:0},{clientX:distance,clientY:0}],preventDefault(){this.prevented=true}});
 const content=elements['artifact-content'];
 const start=touch(100);content.events.touchstart(start);assert.equal(start.prevented,true);assert.equal(content.style.touchAction,'none');
 content.events.touchmove(touch(200));
 assert.equal(content.children[0].style.fontSize,'24px');
 content.events.touchmove(touch(50));assert.equal(content.children[0].style.fontSize,'6px');
 content.events.touchcancel();content.events.touchmove(touch(300));assert.equal(content.children[0].style.fontSize,'6px');
 assert.equal(content.children[0].style.whiteSpace,'pre-wrap');
 elements['artifact-expand'].onclick();assert.equal(elements['artifact-expand'].textContent,'Collapse');
 fileName='notes.md';await vm.runInContext("selectArtifact({absolute:'C:/notes.md'})",ctx);
 assert.equal(content.children[0].tag,'article');assert.equal(elements['artifact-full'].textContent,'Expand document ↗');
 const fullClick={preventDefault(){this.prevented=true}};elements['artifact-full'].onclick(fullClick);assert.equal(fullClick.prevented,true);assert.equal(elements['artifact-expand'].textContent,'Collapse');
 kind='image';await vm.runInContext("selectArtifact({absolute:'C:/x.png'})",ctx);
 assert.equal(typeof elements['artifact-full'].onclick,'function');assert.match(elements['artifact-full'].href,/api\/artifacts\/file/);
 content.events.touchstart(touch(100));content.events.touchmove(touch(150));assert.equal(content.children[0].style.width,'150%');
 content.events.touchmove(touch(999));assert.equal(content.children[0].style.width,'400%');
 content.events.touchend({touches:[]});

 kind='pdf';await vm.runInContext("selectArtifact({absolute:'C:/x.pdf'})",ctx);assert.equal(content.children[0].tag,'div');
 content.events.touchstart(touch(100));content.events.touchmove(touch(200));assert.equal(content.children[0].style.width,'200%');
 const safari={preventDefault(){this.prevented=true}};content.events.gesturestart(safari);assert.equal(safari.prevented,true);
 const one={touches:[{clientX:40,clientY:40}],preventDefault(){this.prevented=true}};
 content.events.touchstart(one);assert.equal(one.prevented,true);const before=content.scrollTop;
 content.events.touchmove({touches:[{clientX:40,clientY:10}],preventDefault(){}});assert.equal(content.scrollTop,before+30);

 ctx.rendered=rendered;vm.runInContext("configureArtifactTools('markdown',rendered)",ctx);
 content.events.touchstart(touch(100));content.events.touchmove(touch(200));assert.equal(rendered.style.fontSize,'32px');assert.equal(elements['artifact-wrap'],undefined);
 const wideTable={scrollWidth:900,clientWidth:300,scrollLeft:0};
 const tableTouch={target:{closest:selector=>selector.startsWith('.table')?wideTable:null},touches:[{clientX:200,clientY:100}],preventDefault(){}};
 content.events.touchstart(tableTouch);content.events.touchmove({touches:[{clientX:80,clientY:80}],preventDefault(){}});
 assert.equal(wideTable.scrollLeft,120,'Horizontal swipes move a wide nested table');
 content.events.touchend({touches:[]});
 const summaryTouch={target:{closest:()=>({})},touches:[{clientX:0,clientY:0}],preventDefault(){this.prevented=true}};
 content.events.touchstart(summaryTouch);assert.equal(summaryTouch.prevented,undefined,'Markdown summary taps remain native');
 kind='html';await vm.runInContext("selectArtifact({absolute:'C:/x.html'})",ctx);assert.equal(elements['artifact-content'].children[0].attrs.sandbox,'allow-scripts');assert.equal(elements['artifact-content'].children[0].attrs.referrerpolicy,'no-referrer');
 assert.equal(content.style.touchAction,'auto');
 kind='video';await vm.runInContext("selectArtifact({absolute:'C:/x.mp4'})",ctx);assert.equal(elements['artifact-content'].children[0].controls,true);assert.equal(elements['artifact-content'].children[0].preload,'metadata');
 elements['artifact-close'].onclick();assert.equal(elements['artifact-viewer'].hidden,true);assert.equal(elements['artifact-expand'].textContent,'Expand');assert.equal(elements['artifact-content'].children.length,0);
 fail=true;await vm.runInContext("selectArtifact({absolute:'C:/gone.txt'})",ctx);assert.equal(elements['artifact-preview-note'].textContent,'File not found.');
 elements['artifact-search'].value='日本語 & text';await vm.runInContext('loadArtifacts()',ctx);assert.match(requests.at(-1).url,/q=%E6%97%A5/);assert.match(requests.at(-1).url,/%26/);
 console.log('Artifact UI passed: listing, literal text, selected-file links, sandboxed HTML, media controls, close, errors, Unicode search.');
}
run().catch(error=>{console.error(error);process.exitCode=1});
