'use strict';
// The public website never executes HTML or JavaScript from scraped data.
// All event text is rendered with textContent/createTextNode.
(() => {
  const $ = id => document.getElementById(id);
  const state = {events: [], selectedTowns: new Set(), allTowns: [], ready:false};
  const slideshows = new Map();
  const fallbackArtwork = 'images/hendomusic-logo.png';
  const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
  const slideObserver = 'IntersectionObserver' in window ? new IntersectionObserver(items => {
    for (const item of items) {
      const slide = slideshows.get(item.target);
      if (slide) slide.visible = item.isIntersecting;
    }
  }, {rootMargin: '80px'}) : null;
  function changeSlide(slide) {
    if (slide.loading || !slide.container.isConnected || slide.urls.length < 2) return;
    const next = (slide.index + 1) % slide.urls.length;
    slide.loading = true;
    const incoming = slide.back;
    incoming.onload = () => {
      if (!slide.container.isConnected) return;
      incoming.classList.add('is-visible');
      slide.front.classList.remove('is-visible');
      const previous = slide.front;
      slide.front = incoming;
      slide.back = previous;
      slide.index = next;
      slide.loading = false;
    };
    incoming.onerror = () => {slide.loading = false;slide.urls.splice(next, 1);};
    incoming.style.objectFit = slide.urls[next]===fallbackArtwork ? 'contain' : '';
    incoming.src = slide.urls[next];
  }
  // One timer for the whole site, not one timer per event card.
  window.setInterval(() => {
    if (document.hidden || reduceMotion.matches) return;
    for (const slide of slideshows.values()) {
      if (!slideObserver || slide.visible) changeSlide(slide);
    }
  }, 5000);
  function makeArtwork(e) {
    const frame = document.createElement('div');frame.className='art-frame';
    const front = document.createElement('img');front.className='art is-visible';front.src=imgURL(e.image);
    if(e.image_source==='placeholder'||imgURL(e.image)===fallbackArtwork)front.style.objectFit='contain';
    front.alt='';front.loading='lazy';front.onerror=()=>{front.onerror=null;front.style.objectFit='contain';front.src=fallbackArtwork;};
    frame.appendChild(front);
    const urls = Array.isArray(e.image_slides) ? [...new Set(e.image_slides.map(imgURL))] : [];
    if (urls.length > 1 && !reduceMotion.matches) {
      const back = document.createElement('img');back.className='art';back.alt='';
      frame.appendChild(back);
      slideshows.set(frame,{container:frame,front,back,urls,index:Math.max(0,urls.indexOf(imgURL(e.image))),loading:false,visible:false});
      if (slideObserver) slideObserver.observe(frame);
    }
    return frame;
  }
  const fmtDay = new Intl.DateTimeFormat('en-US',{weekday:'long',month:'long',day:'numeric',timeZone:'UTC'});
  const fmtShort = new Intl.DateTimeFormat('en-US',{month:'short',day:'numeric',year:'numeric',timeZone:'UTC'});
  const dateOf = s => new Date(s+'T12:00:00Z');
  const text = (tag,s,cls='') => {const e=document.createElement(tag);e.textContent=String(s || '');if(cls)e.className=cls;return e;};
  const safeURL = u => {try {const p=new URL(String(u||''));return ['https:','http:'].includes(p.protocol)&&!p.username&&!p.password?p.href:'';}catch{return '';}};
  const link = (label,url) => {const val=safeURL(url);if(!val)return document.createTextNode(String(label||''));const a=text('a',label);a.href=val;a.target='_blank';a.rel='noopener noreferrer';return a;};
  const imgURL = src => {const s=String(src||'');if(s==='images/placeholder.svg')return fallbackArtwork;if(/^images\/[a-zA-Z0-9_.-]+$/.test(s)&&!s.includes('..'))return s;return safeURL(s)||fallbackArtwork;};
  const clock = s => {if(!/^\d\d:\d\d$/.test(s||''))return '';const [h,m]=s.split(':').map(Number);return `${h%12||12}:${String(m).padStart(2,'0')} ${h>=12?'PM':'AM'}`;};
  const daySort = (a,b) => a.date.localeCompare(b.date)||(a.start||'99:99').localeCompare(b.start||'99:99')||a.title.localeCompare(b.title);
  const currentDay = () => new Intl.DateTimeFormat('en-CA',{timeZone:state.timezone || 'America/New_York',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());
  function titleNode(e) {
    const el=document.createElement('h3');el.className='event-title';
    const parts=Array.isArray(e.title_parts)?e.title_parts:[];
    if(parts.length){for(const p of parts)el.appendChild(link(p.text,p.url));}
    else el.appendChild(document.createTextNode(e.title||''));
    // A separate festival/event website may coexist with all individual artist links.
    if(e.event_url){const l=link('Event details',e.event_url);if(l.nodeType===1){l.className='event-label';el.appendChild(l);}}
    return el;
  }
  function makeCard(e) {
    const card=document.createElement('article');card.className='event';
    card.appendChild(makeArtwork(e));
    const body=document.createElement('div');body.className='event-content';body.appendChild(titleNode(e));
    const venue=text('p','', 'venue-line');venue.appendChild(link(e.venue||'Venue to be confirmed',e.venue_url));if(e.town)venue.appendChild(text('span',e.town,'town'));body.appendChild(venue);
    if(e.start||e.end){let s=clock(e.start);if(e.end)s+=(s?' – ':'')+clock(e.end);body.appendChild(text('p',s,'time-line'));}
    if(e.genres&&e.genres.length)body.appendChild(text('p',e.genres.join(' · '),'genre-line'));
    if(e.description)body.appendChild(text('p',e.description,'event-notes'));
    if(e.maps_url){const l=link('Map / directions',e.maps_url);if(l.nodeType===1){l.className='map-link';body.appendChild(l);}}
    card.appendChild(body);return card;
  }
  function renderAnnouncement(settings) {
    const host=$('announcement');
    if(!host)return;
    const a=(settings||{}).announcement||{};
    host.replaceChildren();
    if(!a.enabled || !(String(a.text||'').trim() || a.image)) {host.hidden=true;return;}
    const picture=imgURL(a.image);
    if(a.image && picture!==fallbackArtwork) {
      const img=document.createElement('img');img.src=picture;img.alt='Announcement flyer';img.className='announcement-image';
      img.onerror=()=>{img.remove();};
      const dest=safeURL(a.url);
      if(dest){const anchor=document.createElement('a');anchor.href=dest;anchor.target='_blank';anchor.rel='noopener noreferrer';anchor.appendChild(img);host.appendChild(anchor);}
      else host.appendChild(img);
    }
    if(String(a.text||'').trim() || safeURL(a.url)) {
      const copy=document.createElement('div');copy.className='announcement-copy';
      if(String(a.text||'').trim())copy.appendChild(text('p',a.text,'announcement-message'));
      if(safeURL(a.url)){
        const l=link('More information',a.url);
        if(l.nodeType===1){l.className='announcement-link';copy.appendChild(l);}
      }
      host.appendChild(copy);
    }
    host.hidden=false;
  }
  // An announcement is live data, not a cacheable application asset.
  // Only local file previews may use the generated JS settings snapshot.
  if(window.location.protocol==='file:'){
    renderAnnouncement(window.HENDO_SITE_SETTINGS);
  }else{
    fetch('site-settings.json',{cache:'no-store'})
      .then(r=>{if(!r.ok)throw new Error(`HTTP ${r.status}`);return r.json();})
      .then(renderAnnouncement)
      .catch(()=>renderAnnouncement({})); // Never revive a stale warning.
  }
  // Desktop stays expanded; only phone/tablet-sized screens begin collapsed.
  const filterDetails=$('filter-details');
  const mobileFilters=window.matchMedia('(max-width: 700px)');
  function updateFilterMode(){filterDetails.open=!mobileFilters.matches;}
  updateFilterMode();
  if (mobileFilters.addEventListener) mobileFilters.addEventListener('change',updateFilterMode);
  else if (mobileFilters.addListener) mobileFilters.addListener(updateFilterMode);
  function buildLocations() {
    const places=[...new Set(state.events.map(e=>e.town||'Other / Unknown'))].sort((a,b)=>a.localeCompare(b));
    state.allTowns=places;state.selectedTowns=new Set(places);
    const host=$('locations-list');host.replaceChildren();
    for(const name of places){const lab=document.createElement('label');const box=document.createElement('input');box.type='checkbox';box.value=name;box.checked=true;box.addEventListener('change',()=>{box.checked?state.selectedTowns.add(name):state.selectedTowns.delete(name);labelLocation();render();});lab.appendChild(box);lab.appendChild(document.createTextNode(name));host.appendChild(lab);}
    labelLocation();
  }
  function labelLocation() {const count=state.selectedTowns.size,total=state.allTowns.length;$('location-button').textContent=count===total?'All locations':`${count} of ${total} locations`;}
  function render(){
    if(!state.ready)return;
    const q=$('search').value.toLowerCase().trim(),genre=$('genre').value,today=currentDay();
    const subset=state.events.filter(e=>{
      if(!$('show-past').checked&&e.date<today)return false;
      if(!state.selectedTowns.has(e.town||'Other / Unknown'))return false;
      if(genre&&!(e.genres||[]).includes(genre))return false;
      const hay=[e.title,e.venue,e.town,e.description,...(e.genres||[]),...(e.acts||[]).map(a=>a.name)].join(' ').toLowerCase();
      return !q||hay.includes(q);
    });
    const order=$('sort').value;
    subset.sort(order==='venue'?(a,b)=>a.date.localeCompare(b.date)||a.venue.localeCompare(b.venue)||daySort(a,b):order==='artist'?(a,b)=>a.date.localeCompare(b.date)||a.title.localeCompare(b.title)||daySort(a,b):daySort);
    if(slideObserver)slideObserver.disconnect();
    slideshows.clear();
    const host=$('events');host.replaceChildren();let current='';let group=null;
    for(const e of subset){
      const day=e.date;
      if(day!==current){current=day;const section=document.createElement('section');const heading=text('h2',fmtDay.format(dateOf(day)),'date-title');section.appendChild(heading);group=document.createElement('div');group.className='cards';section.appendChild(group);host.appendChild(section);}
      group.appendChild(makeCard(e));
    }
    $('empty').hidden=subset.length>0;
    $('summary').textContent=`Showing ${subset.length} of ${state.events.length} shows`;
  }
  function init(data){
    if(!data||!Array.isArray(data.events))throw new Error('Invalid event package');
    state.timezone=data.timezone || 'America/New_York';state.events=data.events;$('week-label').textContent=`${fmtShort.format(dateOf(data.start_date))} – ${fmtShort.format(dateOf(data.end_date))}`;
    document.title=`${data.site_name || 'HendoMusic'} | ${fmtShort.format(dateOf(data.start_date))} – ${fmtShort.format(dateOf(data.end_date))}`;
    buildLocations();
    const names=[...new Set(data.events.flatMap(e=>Array.isArray(e.genres)?e.genres:[]))].sort((a,b)=>a.localeCompare(b));
    for(const genre of names){const opt=document.createElement('option');opt.value=genre;opt.textContent=genre;$('genre').appendChild(opt);}
    // On an archived historical week, display everything by default.
    if(data.end_date<currentDay())$('show-past').checked=true;
    state.ready=true;render();
  }
  $('location-button').addEventListener('click',()=>{const p=$('locations-panel');p.hidden=!p.hidden;$('location-button').setAttribute('aria-expanded',String(!p.hidden));});
  $('location-done').addEventListener('click',()=>{$('locations-panel').hidden=true;$('location-button').setAttribute('aria-expanded','false');});
  $('location-all').addEventListener('click',()=>{state.selectedTowns=new Set(state.allTowns);$('locations-list').querySelectorAll('input').forEach(x=>x.checked=true);labelLocation();render();});
  $('location-none').addEventListener('click',()=>{state.selectedTowns.clear();$('locations-list').querySelectorAll('input').forEach(x=>x.checked=false);labelLocation();render();});
  document.addEventListener('click',e=>{if(!e.target.closest('.place-control')){$('locations-panel').hidden=true;$('location-button').setAttribute('aria-expanded','false');}});
  for(const name of ['search','genre','sort','show-past'])$(name).addEventListener(name==='search'?'input':'change',render);
  // Online: load JSON package on demand. file://: fallback to a generated
  // inlined JS data package for immediate offline preview without a server.
  fetch('events.json',{cache:'no-store'}).then(r=>{if(!r.ok)throw new Error(`HTTP ${r.status}`);return r.json();}).then(init).catch(()=>{
    if(window.HENDO_OFFLINE_EVENTS){init(window.HENDO_OFFLINE_EVENTS);return;}
    $('week-label').textContent='Unable to load event data';$('summary').textContent='Check that events.json is beside index.html.';
  });
})();
