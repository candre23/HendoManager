"use strict";
// Progressive enhancement for local-only event review. No third-party packages.
(function(){
 const form=document.querySelector('form[action="/events/save"]');
 if(!form)return;
 const count=document.getElementById('act-count');
 const container=document.getElementById('acts');
 document.getElementById('add-act').addEventListener('click',()=>{
   const n=Number(count.value);
   if(n>=24){alert('Maximum 24 performers per event');return;}
   let source=document.getElementById('act-template').innerHTML.replaceAll('__N__',String(n));
   const holder=document.createElement('div');holder.innerHTML=source;
   const row=holder.firstElementChild;container.appendChild(row);count.value=String(n+1);
   wire(row);
 });
 function lookup(row,field,hidden,endpoint){
   const input=row.querySelector(field), id=row.querySelector(hidden), results=input.parentNode.querySelector('.results');
   if(!input||!id||!results)return;
   let serial=0;
   input.addEventListener('input',async()=>{
     id.value='';results.replaceChildren();
     const q=input.value.trim(), current=++serial;
     if(q.length<2)return;
     try{
       const resp=await fetch(endpoint+encodeURIComponent(q),{credentials:'same-origin'});
       if(!resp.ok)return;
       const items=await resp.json();
       if(current!==serial)return;
       for(const item of items){
         const button=document.createElement('button');button.type='button';
         button.textContent=(item.name||item.display_name)+(item.kind?' ['+item.kind+']':'')+(item.website?' | link available':'');
         button.addEventListener('click',()=>{
           input.value=item.name||item.display_name;id.value=item.id;results.replaceChildren();
         });
         results.appendChild(button);
       }
     }catch(_e){results.replaceChildren();}
   });
   if(!id.value&&input.value.trim().length>1)input.dispatchEvent(new Event('input'));
 }
 function wire(row){
   const remove=row.querySelector('.remove-act');
   if(remove)remove.addEventListener('click',()=>{
     row.querySelector('.remove-flag').value='1';row.classList.add('removed');
     const preferred=row.querySelector('input[name="featured_slot"]');
     if(preferred&&preferred.checked){document.querySelector('input[name="featured_slot"][value=""]').checked=true;}
   });
   lookup(row,'.artist-search','.artist-id','/lookup-artists?q=');
 }
 for(const row of container.querySelectorAll('.act'))wire(row);
 lookup(form,'.venue-search','.venue-id','/lookup-venues?q=');
})();
