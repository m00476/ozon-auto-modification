const csrf=document.querySelector('meta[name="csrf-token"]').content;
const out=document.querySelector('#output');
const accountSelect=document.querySelector('#scan-account');
const shopSelect=document.querySelector('#scan-shop');
const candidateSummary=document.querySelector('#candidate-summary');
const candidateTasks=document.querySelector('#candidate-tasks');
let candidateGeneration=0;
let candidateRequestsInFlight=0;
let shopGeneration=0;

async function api(path,method='GET',body){
  const r=await fetch(path,{method,headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:body?JSON.stringify(body):undefined});
  let data;
  try{data=await r.json()}catch{data={error:'请求失败，响应不可读取'}}
  out.textContent=JSON.stringify(data,null,2);
  if(!r.ok)throw new Error(data.error||'请求失败');
  return data;
}

function option(label,value=''){
  const element=document.createElement('option');
  element.value=String(value);
  element.textContent=label;
  return element;
}

function selectedTarget(){
  const accountId=Number(accountSelect.value);
  const shopId=Number(shopSelect.value);
  if(!Number.isInteger(accountId)||accountId<=0||!Number.isInteger(shopId)||shopId<=0){
    out.textContent='请先选择账号和店铺';
    return null;
  }
  return {accountId,shopId};
}

function cell(tag,value){
  const element=document.createElement(tag);
  element.textContent=value===null||value===undefined?'—':String(value);
  return element;
}

function emptyState(container,message){
  const empty=document.createElement('p');
  empty.className='empty-state';
  empty.textContent=message;
  container.replaceChildren(empty);
}

function clearCandidatePreview(message='候选预览已清除，请重新生成。'){
  emptyState(candidateSummary,message);
  emptyState(candidateTasks,message);
}

function invalidateCandidatePreview(message){
  candidateGeneration+=1;
  clearCandidatePreview(message);
}

function candidateTargetIsCurrent(generation,accountId,shopId){
  return candidateGeneration===generation
    &&Number(accountSelect.value)===accountId
    &&Number(shopSelect.value)===shopId;
}

function table(columns,rows,statusKey){
  const wrapper=document.createElement('div');
  wrapper.className='table-scroll';
  wrapper.tabIndex=0;
  const element=document.createElement('table');
  const head=document.createElement('thead');
  const headRow=document.createElement('tr');
  columns.forEach(column=>headRow.append(cell('th',column.label)));
  head.append(headRow);
  const body=document.createElement('tbody');
  rows.forEach(row=>{
    const bodyRow=document.createElement('tr');
    columns.forEach(column=>{
      const bodyCell=cell('td',column.key===statusKey?'':row[column.key]);
      if(column.key===statusKey){
        const badge=document.createElement('span');
        badge.className='status-badge';
        badge.textContent=row[column.key]===null||row[column.key]===undefined?'—':String(row[column.key]);
        bodyCell.replaceChildren(badge);
      }
      bodyRow.append(bodyCell);
    });
    body.append(bodyRow);
  });
  element.append(head,body);
  wrapper.append(element);
  return wrapper;
}

function renderCandidates(preview){
  const summary=Array.isArray(preview.summary)?preview.summary:[];
  const tasks=Array.isArray(preview.tasks)?preview.tasks:[];
  if(summary.length){
    const version=document.createElement('p');
    version.className='vocabulary-version';
    version.textContent='词表版本：'+(preview.vocabulary_version??'—');
    const summaryTable=table([
      {key:'chinese_category',label:'中文类目'},
      {key:'proposed_name',label:'候选标题'},
      {key:'task_count',label:'商品数'},
    ],summary);
    candidateSummary.replaceChildren(version,summaryTable);
  }else{
    emptyState(candidateSummary,'当前店铺没有可预览的候选分组。');
  }
  if(tasks.length){
    candidateTasks.replaceChildren(table([
      {key:'task_id',label:'任务 ID'},
      {key:'item_id',label:'商品 ID'},
      {key:'current_name',label:'当前名称'},
      {key:'chinese_category',label:'中文类目'},
      {key:'proposed_name',label:'候选标题'},
      {key:'status',label:'状态'},
    ],tasks,'status'));
  }else{
    emptyState(candidateTasks,'当前店铺没有候选商品明细。');
  }
}

document.querySelector('#account-form').onsubmit=e=>{e.preventDefault();api('/api/accounts','POST',Object.fromEntries(new FormData(e.target)))};
document.querySelector('#shop-form').onsubmit=e=>{e.preventDefault();api('/api/shops','POST',Object.fromEntries(new FormData(e.target)))};

async function loadShops(){
  const generation=++shopGeneration;
  const accountId=accountSelect.value;
  shopSelect.replaceChildren(option('请选择店铺'));
  if(!accountId)return;
  const shops=await api('/api/accounts/'+accountId+'/shops');
  if(generation!==shopGeneration||accountSelect.value!==accountId)return;
  shops.forEach(shop=>shopSelect.append(option(shop.display_name,shop.id)));
}

async function loadAccounts(){
  const accounts=await api('/api/accounts');
  accounts.forEach(account=>accountSelect.append(option(account.account_code,account.id)));
}

accountSelect.onchange=()=>{
  invalidateCandidatePreview('账号已切换，候选预览已清除。');
  loadShops();
};
shopSelect.onchange=()=>invalidateCandidatePreview('店铺已切换，候选预览已清除。');
loadAccounts();

document.querySelectorAll('[data-control]').forEach(b=>b.onclick=async()=>{
  if(b.dataset.control==='scan'||b.dataset.control==='candidates'){
    const target=selectedTarget();
    if(!target)return;
    const {accountId,shopId}=target;
    const generation=b.dataset.control==='candidates'?++candidateGeneration:null;
    if(generation!==null){
      clearCandidatePreview('正在生成候选标题…');
      candidateRequestsInFlight+=1;
    }
    b.disabled=true;
    try{
      if(b.dataset.control==='scan'){
        await api('/api/control/scan','POST',{mode:'scan',account_id:accountId,shop_id:shopId});
      }else{
        await api('/api/control/candidates','POST',{mode:'candidate',account_id:accountId,shop_id:shopId});
        if(!candidateTargetIsCurrent(generation,accountId,shopId))return;
        const preview=await api('/api/candidates?account_id='+encodeURIComponent(accountId)+'&shop_id='+encodeURIComponent(shopId));
        if(!candidateTargetIsCurrent(generation,accountId,shopId))return;
        renderCandidates(preview);
      }
    }finally{
      if(generation!==null){
        candidateRequestsInFlight-=1;
        b.disabled=candidateRequestsInFlight>0;
      }else{
        b.disabled=false;
      }
    }
    return;
  }
  await api('/api/control/'+b.dataset.control,'POST',{});
});

document.querySelectorAll('[data-login]').forEach(b=>b.onclick=()=>{const id=prompt('账号 ID');if(id)api('/api/accounts/'+id+'/login/'+b.dataset.login,'POST',{})});
document.querySelector('#refresh').onclick=async()=>{const accounts=await api('/api/accounts');const shops=await Promise.all(accounts.map(a=>api('/api/accounts/'+a.id+'/shops')));const [stats,makeup,history,tasks]=await Promise.all([api('/api/stats'),api('/api/makeup'),api('/api/history'),api('/api/tasks/history')]);out.textContent=JSON.stringify({accounts,shops,stats,makeup,history,tasks},null,2)};
