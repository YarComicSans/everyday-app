"use strict";
const pane=document.getElementById("review-pane"),overview=document.getElementById("overview"),external=document.getElementById("external"),tabs=[...document.querySelectorAll(".tab")];
function select(key,url){
  for(const t of tabs){const active=t.dataset.stage===key;t.classList.toggle("active",active);if(active)t.setAttribute("aria-current","page");else t.removeAttribute("aria-current");}
  const home=key==="overview";overview.hidden=!home;pane.hidden=home;external.hidden=home;
  if(!home){if(pane.getAttribute("src")!==url)pane.setAttribute("src",url);external.setAttribute("href",url);pane.title=tabs.find(t=>t.dataset.stage===key)?.textContent||"Review section";}
}
for(const b of document.querySelectorAll("button[data-stage]"))b.addEventListener("click",()=>select(b.dataset.stage,b.dataset.url));
