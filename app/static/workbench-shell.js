'use strict';
(function(){
  const button=document.getElementById('workspaceNavToggle');
  if(!button)return;
  const key='bookworld.navigation.compact';
  function update(compact){
    document.body.classList.toggle('nav-compact',compact);
    button.setAttribute('aria-expanded',String(!compact));
    button.setAttribute('aria-label',compact?'展开主导航':'收起主导航');
    button.title=compact?'展开主导航':'收起主导航';
  }
  try{update(localStorage.getItem(key)==='true');}catch(_){update(false);}
  button.addEventListener('click',function(){
    const compact=!document.body.classList.contains('nav-compact');
    update(compact);
    try{localStorage.setItem(key,String(compact));}catch(_){}
  });
})();
