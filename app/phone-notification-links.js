// ntfy links open the existing task/worker history and its approval controls.
(() => {
 if(typeof location==='undefined')return;
 const params=new URLSearchParams(location.search),task=params.get('task'),worker=params.get('worker'),view=params.get('view');
 if(task){showView('schedules');openTaskChat(task);}
 else if(worker){showView('metrics');openWorker(worker);}
 else if(view)showView(view);
})();
