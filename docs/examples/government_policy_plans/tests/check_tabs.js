// Offline component-state smoke test. No browser, file URL navigation, or network.
const fs=require('node:fs');
const vm=require('node:vm');
const assert=require('node:assert/strict');
const payload=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));
function element(spec){
  return {...spec,attributes:{},events:{},hidden:!!spec.hidden,
    addEventListener(type,fn){this.events[type]=fn;},
    setAttribute(key,value){this.attributes[key]=String(value);},
    focus(){this.focused=true;}};
}
const cards=payload.cards.map(s=>{
  const tabs=s.tabs.map(t=>element({dataset:{view:t.view},id:t.id}));
  const select=element({value:s.versions[s.versions.length-1].method,dataset:{defaultMethod:s.selected}});
  const versions=s.versions.map(v=>{
    const panels=v.panels.map(p=>element({dataset:{view:p.view},id:p.id,hidden:p.hidden}));
    return {...element({dataset:{method:v.method},hidden:v.hidden}),panels,
      querySelectorAll(selector){assert.equal(selector,'.compare-panel');return panels;}};
  });
  return {dataset:{case:s.id},tabs,select,versions,
    querySelector(selector){assert.equal(selector,'select');return select;},
    querySelectorAll(selector){if(selector==='[role="tab"]')return tabs;if(selector==='.compare-version')return versions;throw Error(selector);}};
});
vm.runInNewContext(payload.script,{document:{querySelectorAll(selector){assert.equal(selector,'.case-comparison');return cards;}}});
let assertions=0;
function check(card,view){
  const version=card.versions.find(v=>v.dataset.method===card.select.value);
  assert.equal(card.versions.filter(v=>!v.hidden).length,1);
  assert.equal(version.hidden,false);
  for(const panel of version.panels)assert.equal(panel.hidden,panel.dataset.view!==view);
  for(const tab of card.tabs){
    assert.equal(tab.attributes['aria-selected'],String(tab.dataset.view===view));
    assert.equal(tab.attributes['aria-controls'],card.dataset.case+'-'+card.select.value+'-'+tab.dataset.view);
  }
  assertions++;
}
for(const card of cards){
  assert.equal(card.select.value,card.select.dataset.defaultMethod);
  check(card,'reader');
  card.tabs[0].events.click();check(card,'markdown');
  for(const version of card.versions){card.select.value=version.dataset.method;card.select.events.change();check(card,'markdown');}
  card.tabs[0].events.keydown({key:'ArrowRight',preventDefault(){}});check(card,'reader');
  assert.equal(card.tabs[1].focused,true);
  card.tabs[1].events.keydown({key:'Home',preventDefault(){}});check(card,'markdown');
  card.tabs[0].events.keydown({key:'End',preventDefault(){}});check(card,'reader');
}
console.log(JSON.stringify({cards:cards.length,tabButtons:cards.length*2,stateTransitionsChecked:assertions,tabClicks:true,methodSwitches:true,restoredSelectionReset:true,arrowHomeEndKeys:true,ariaRelationships:true,browserLayoutTested:false},null,2));
