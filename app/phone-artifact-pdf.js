// PDF.js is served locally: documents never leave this desktop.
let artifactPDF=null;
function closeArtifactPDF(){
 const old=artifactPDF;artifactPDF=null;
 $('artifact-pagination').replaceChildren();
 if(old){old.closed=true;clearTimeout(old.timer);old.render?.cancel();old.task?.destroy().catch(()=>{});}
}
async function openArtifactPDF(url,node){
 closeArtifactPDF();
 const state={node,page:1,closed:false,render:null,task:null,timer:null};artifactPDF=state;
 const controls=metricNode('div',undefined,'pdf-pages');
 const previous=metricNode('button','Previous page'),label=metricNode('span','Loading PDF…'),next=metricNode('button','Next page');
 previous.disabled=next.disabled=true;controls.append(previous,label,next);
 const canvas=metricNode('canvas');canvas.setAttribute('role','img');canvas.style.width='100%';
 $('artifact-pagination').replaceChildren(controls);node.append(canvas);state.canvas=canvas;state.label=label;state.previous=previous;state.next=next;
 try{
  const pdf=await import('/vendor/pdfjs/legacy/build/pdf.mjs');if(state.closed)return;
  pdf.GlobalWorkerOptions.workerSrc='/vendor/pdfjs/legacy/build/pdf.worker.mjs';
  state.task=pdf.getDocument({url,isEvalSupported:false,useWasm:false,disableFontFace:true,cMapUrl:'/vendor/pdfjs/cmaps/',cMapPacked:true,standardFontDataUrl:'/vendor/pdfjs/standard_fonts/'});
  state.doc=await state.task.promise;if(state.closed)return;
  previous.onclick=()=>change(-1);next.onclick=()=>change(1);
  function change(delta){state.page+=delta;$('artifact-content').scrollTop=0;renderArtifactPDF();}
  await renderArtifactPDF();
 }catch(error){if(!state.closed)label.textContent='PDF preview unavailable. Use Open full file or Download original.';}
}
async function renderArtifactPDF(){
 const state=artifactPDF;if(!state?.doc||state.closed)return;
 const serial=state.serial=(state.serial||0)+1;
 state.render?.cancel();
 state.previous.disabled=state.page<=1;state.next.disabled=state.page>=state.doc.numPages;
 state.label.textContent=`Page ${state.page} of ${state.doc.numPages}`;
 try{
  const page=await state.doc.getPage(state.page);if(state.closed||serial!==state.serial)return;
  const base=page.getViewport({scale:1});
  const width=Math.max(200,state.node.clientWidth)*(window.devicePixelRatio||1);
  const scale=Math.min(width/base.width,4096/base.width,4096/base.height,Math.sqrt(8000000/(base.width*base.height)));
  const viewport=page.getViewport({scale});
  // Render offscreen so a cancelled/slow render never blanks the visible page.
  const buffer=document.createElement('canvas');buffer.width=Math.ceil(viewport.width);buffer.height=Math.ceil(viewport.height);
  state.render=page.render({canvasContext:buffer.getContext('2d'),viewport});await state.render.promise;
  if(state.closed||serial!==state.serial)return;
  state.canvas.width=buffer.width;state.canvas.height=buffer.height;state.canvas.getContext('2d').drawImage(buffer,0,0);
  state.canvas.setAttribute('aria-label',`PDF page ${state.page} of ${state.doc.numPages}`);
 }catch(error){if(error.name!=='RenderingCancelledException'&&!state.closed&&serial===state.serial)state.label.textContent='Could not render this page. Open full file to view it.';}
}
function scheduleArtifactPDF(){if(artifactPDF){clearTimeout(artifactPDF.timer);artifactPDF.timer=setTimeout(renderArtifactPDF,150);}}
