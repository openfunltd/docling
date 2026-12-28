
document.querySelectorAll('.case-comparison').forEach(card=>{
  let view='reader';
  const select=card.querySelector('select');
  if(select.dataset.defaultMethod)select.value=select.dataset.defaultMethod;
  const tabs=[...card.querySelectorAll('[role="tab"]')];
  function show(next){
    view=next;
    card.querySelectorAll('.compare-version').forEach(v=>{
      v.hidden=v.dataset.method!==select.value;
      v.querySelectorAll('.compare-panel').forEach(p=>{
        p.hidden=p.dataset.view!==view;
        p.setAttribute('aria-labelledby',card.dataset.case+'-tab-'+p.dataset.view);
      });
    });
    tabs.forEach(t=>{
      const active=t.dataset.view===view;
      t.setAttribute('aria-selected',String(active));t.tabIndex=active?0:-1;
      t.setAttribute('aria-controls',card.dataset.case+'-'+select.value+'-'+t.dataset.view);
    });
  }
  tabs.forEach((t,i)=>{
    t.addEventListener('click',()=>show(t.dataset.view));
    t.addEventListener('keydown',e=>{
      let n;if(e.key==='ArrowRight'||e.key==='ArrowLeft')n=1-i;
      else if(e.key==='Home')n=0;else if(e.key==='End')n=1;else return;
      e.preventDefault();show(tabs[n].dataset.view);tabs[n].focus();
    });
  });
  select.addEventListener('change',()=>show(view));show(view);
});
