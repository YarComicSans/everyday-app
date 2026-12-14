"use strict";
const get=id=>document.getElementById(id);
const fields=["source","scope","severity","category","search"];
const rows=[...get("findings").querySelectorAll(".finding")];
function filter(){
  const s=get("source").value,g=get("scope").value,v=get("severity").value,c=get("category").value,q=get("search").value.toLowerCase().trim();
  const severityMatches = r => !v || (v==="objective" ? ["error","violation"].includes(r.dataset.severity) : v==="judgment" ? ["warning","advisory"].includes(r.dataset.severity) : v===r.dataset.severity);
  let n=0;
  for(const r of rows){
    r.hidden=!!((s&&r.dataset.source!==s)||(g&&r.dataset.group!==g)||!severityMatches(r)||(c&&r.dataset.category!==c)||!r.textContent.toLowerCase().includes(q));
    if(!r.hidden)n++;
  }
  get("count").textContent=n+" of "+rows.length+" shown";
  get("empty").hidden=n!==0;
  for(const button of document.querySelectorAll(".source-chip"))button.setAttribute("aria-pressed",String(button.dataset.source===s));
}
for(const id of fields)get(id).addEventListener(id==="search"?"input":"change",filter);
get("reset-filters").addEventListener("click",()=>{
  for(const id of fields)get(id).value=id==="scope"?"new":"";
  filter();
});
for(const b of document.querySelectorAll("[data-findings-jump]")){
  b.addEventListener("click",()=>{
    get("source").value=b.dataset.source||"";
    get("scope").value=b.dataset.scope||"";
    get("severity").value=b.dataset.severity||"";
    get("category").value=b.dataset.category||"";
    get("search").value="";
    filter();
    if(!b.classList.contains("source-chip"))get("findings-section").scrollIntoView?.({block:"start",behavior:"instant"});
  });
}
for(const b of document.querySelectorAll("[data-expand-group]")){
  const items=[...get(b.dataset.expandGroup).querySelectorAll("details")];
  const sync=()=>{
    const allOpen=items.length>0&&items.every(d=>d.open);
    b.setAttribute("aria-expanded",String(allOpen));
    b.textContent=allOpen?"Collapse review topics":"Expand review topics";
  };
  b.addEventListener("click",()=>{const open=!items.every(d=>d.open);for(const d of items)d.open=open;sync();});
  for(const d of items)d.addEventListener("toggle",sync);
}
for(const b of document.querySelectorAll("[data-evidence-target]")){
  b.addEventListener("click",()=>{
    const d=document.querySelector("#evidence-limitations ."+b.dataset.evidenceTarget);
    if(d){d.open=true;d.querySelector("summary").focus({preventScroll:true});}
  });
}
filter();
