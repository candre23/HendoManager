/* Browser-side, dependency-free 200x200 thumbnail cropper. No file uploaded
   until the enclosing metadata form is explicitly submitted. */
(()=>{
  function init(panel){
    const canvas=panel.querySelector('canvas'), ctx=canvas.getContext('2d');
    const choose=panel.querySelector('.crop-file'),zoom=panel.querySelector('.crop-zoom');
    const result=panel.querySelector('.crop-result');
    const saveButton=panel.closest('form.agent-quick-crop')?.querySelector('.agent-save-crop');
    let image=null,x=0,y=0,scale=1,active=false,lastX=0,lastY=0,dirty=false;
    const updateSave=()=>{if(saveButton)saveButton.disabled=!(image&&dirty);};
    const draw=()=>{
      ctx.fillStyle='#fff';ctx.fillRect(0,0,200,200);
      if(!image){updateSave();return;}
      const factor=Math.max(200/image.width,200/image.height)*scale;
      const width=image.width*factor,height=image.height*factor;
      const limitX=Math.max(0,(width-200)/2),limitY=Math.max(0,(height-200)/2);
      x=Math.max(-limitX,Math.min(limitX,x));y=Math.max(-limitY,Math.min(limitY,y));
      ctx.drawImage(image,(200-width)/2+x,(200-height)/2+y,width,height);
      result.value='';
      updateSave();
    };
    const load=file=>{
      if(!file || !file.type.startsWith('image/')){alert('Choose an image file.');return;}
      if(file.size>15*1024*1024){alert('Image must be under 15 MB.');return;}
      const blob=URL.createObjectURL(file),candidate=new Image();
      candidate.onload=()=>{image=candidate;scale=1;x=0;y=0;zoom.value='1';dirty=true;draw();URL.revokeObjectURL(blob);};
      candidate.onerror=()=>{URL.revokeObjectURL(blob);alert('This image format could not be decoded by the browser.');};
      candidate.src=blob;
    };
    const selectManual=()=>{const control=panel.closest('form')?.querySelector('input[name="art_choice"][value="manual"]');
      if(control)control.checked=true;};
    choose.addEventListener('change',()=>{load(choose.files[0]);selectManual();});
    panel.querySelectorAll('.agent-load-source').forEach(button=>button.addEventListener('click',()=>{
      const src=button.dataset.src;if(!src || !src.startsWith('/agent/proposals/artwork?'))return;
      const candidate=new Image();
      candidate.onload=()=>{image=candidate;scale=1;x=0;y=0;zoom.value='1';dirty=true;draw();selectManual();};
      candidate.onerror=()=>alert('Could not read original image from Manager.');candidate.src=src;
    }));
    panel.addEventListener('paste',event=>{const item=[...(event.clipboardData?.items||[])].find(i=>i.type.startsWith('image/'));
      if(item){event.preventDefault();load(item.getAsFile());selectManual();}});
    panel.addEventListener('dragover',event=>{event.preventDefault();});
    panel.addEventListener('drop',event=>{event.preventDefault();load(event.dataTransfer?.files?.[0]);selectManual();});
    zoom.addEventListener('input',()=>{scale=Number(zoom.value);dirty=true;draw();});
    canvas.addEventListener('pointerdown',e=>{if(!image)return;active=true;lastX=e.clientX;lastY=e.clientY;canvas.setPointerCapture(e.pointerId);});
    canvas.addEventListener('pointermove',e=>{if(!active)return;const r=canvas.getBoundingClientRect();x+=(e.clientX-lastX)*200/r.width;
      y+=(e.clientY-lastY)*200/r.height;dirty=true;lastX=e.clientX;lastY=e.clientY;draw();});
    for(const name of ['pointerup','pointercancel'])canvas.addEventListener(name,()=>{active=false;});
    const form=panel.closest('form');
    if(form)form.addEventListener('submit',e=>{
      if(!image||!dirty)return;
      try{
        // The original selected file never travels over the wire; only
        // the finished 200x200 JPEG does.
        result.value=canvas.toDataURL('image/jpeg',0.88);
      }catch(err){e.preventDefault();alert('Could not prepare cropped JPEG: '+err.message);}
    });
    const existing=panel.getAttribute('data-existing-url');
    if(existing){const previous=new Image();previous.onload=()=>{if(!image){image=previous;dirty=false;draw();}};
      previous.src=existing;}
    draw();
  }
  // Keep the two triage actions aligned. The non-performer action requires
  // an explicit second confirmation before a database change is submitted.
  document.querySelectorAll('.triage-toggle').forEach(button=>{
    button.addEventListener('click',()=>{
      const panel=document.getElementById(button.getAttribute('aria-controls'));
      if(!panel)return;
      panel.hidden=!panel.hidden;
      button.setAttribute('aria-expanded',String(!panel.hidden));
    });
  });
  document.querySelectorAll('.thumb-editor').forEach(init);
})();
