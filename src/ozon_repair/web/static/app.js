const csrf=document.querySelector('meta[name="csrf-token"]').content;
const out=document.querySelector('#output');
const accountSelect=document.querySelector('#scan-account');
const shopSelect=document.querySelector('#scan-shop');
const candidateSummary=document.querySelector('#candidate-summary');
const candidateTasks=document.querySelector('#candidate-tasks');
const reviewSamples=document.querySelector('#review-samples');
const reviewStatus=document.querySelector('#review-status');
const reviewerName=document.querySelector('#reviewer-name');
const reviewPrepare=document.querySelector('[data-review="prepare"]');
const reviewApprove=document.querySelector('[data-review="approve"]');
let candidateGeneration=0;
let candidateRequestsInFlight=0;
let shopGeneration=0;
let reviewGeneration=0;
let reviewRequestsInFlight=0;
let reviewBatch=null;
const reviewerStorageKey='ozon-reviewer-name-v1';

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

function clearReviewState(message='抽样审核已清除，请重新准备。'){
  reviewBatch=null;
  emptyState(reviewSamples,message);
  reviewStatus.textContent=message;
  reviewApprove.disabled=true;
}

function invalidateReview(message){
  reviewGeneration+=1;
  clearReviewState(message);
}

function reviewTargetIsCurrent(generation,accountId,shopId){
  return reviewGeneration===generation
    &&Number(accountSelect.value)===accountId
    &&Number(shopSelect.value)===shopId;
}

function updateReviewApprovalState(){
  const boxes=[...reviewSamples.querySelectorAll('input[data-review-sample]')];
  const allChecked=boxes.length>0&&boxes.every(box=>box.checked);
  reviewApprove.disabled=!reviewBatch
    ||reviewBatch.status!=='pending'
    ||!allChecked
    ||!reviewerName.value.trim()
    ||reviewRequestsInFlight>0;
}

function renderReview(prepared){
  const samples=Array.isArray(prepared.samples)?prepared.samples:[];
  reviewBatch=prepared;
  if(!samples.length){
    clearReviewState('当前批次没有审核样本。');
    return;
  }
  const wrapper=document.createElement('div');
  wrapper.className='table-scroll';
  wrapper.tabIndex=0;
  const element=document.createElement('table');
  const head=document.createElement('thead');
  const headRow=document.createElement('tr');
  ['确认','序号','任务 ID','商品 ID','中文类目','当前标题','俄文候选标题']
    .forEach(label=>headRow.append(cell('th',label)));
  head.append(headRow);
  const body=document.createElement('tbody');
  samples.forEach(sample=>{
    const row=document.createElement('tr');
    const checkCell=document.createElement('td');
    const checkbox=document.createElement('input');
    checkbox.type='checkbox';
    checkbox.dataset.reviewSample=String(sample.task_id);
    checkbox.setAttribute('aria-label','确认样本 '+String(sample.sample_order));
    checkbox.checked=Boolean(sample.confirmed_at);
    checkbox.disabled=prepared.status==='approved';
    checkbox.addEventListener('change',updateReviewApprovalState);
    checkCell.append(checkbox);
    row.append(
      checkCell,
      cell('td',sample.sample_order),
      cell('td',sample.task_id),
      cell('td',sample.item_id),
      cell('td',sample.chinese_category),
      cell('td',sample.current_name),
      cell('td',sample.proposed_name),
    );
    body.append(row);
  });
  element.append(head,body);
  wrapper.append(element);
  reviewSamples.replaceChildren(wrapper);
  const digest=String(prepared.candidate_digest||'').slice(0,12);
  reviewStatus.textContent=prepared.status==='approved'
    ?'本批次已批准：ready='+String(prepared.task_count)+'，审核人：'+String(prepared.reviewer_name||'—')
    :'待审核：共 '+String(prepared.task_count)+' 个候选，抽样 '+String(samples.length)+' 个，摘要 '+digest;
  updateReviewApprovalState();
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
  invalidateReview('账号已切换，抽样审核已清除。');
  loadShops();
};
shopSelect.onchange=()=>{
  invalidateCandidatePreview('店铺已切换，候选预览已清除。');
  invalidateReview('店铺已切换，抽样审核已清除。');
};
loadAccounts();

try{reviewerName.value=localStorage.getItem(reviewerStorageKey)||''}catch{}
reviewerName.addEventListener('input',()=>{
  try{localStorage.setItem(reviewerStorageKey,reviewerName.value)}catch{}
  updateReviewApprovalState();
});

reviewPrepare.onclick=async()=>{
  const target=selectedTarget();
  if(!target)return;
  const {accountId,shopId}=target;
  const generation=++reviewGeneration;
  clearReviewState('正在准备固定抽样…');
  reviewRequestsInFlight+=1;
  reviewPrepare.disabled=true;
  try{
    const prepared=await api('/api/candidate-reviews/prepare','POST',{
      account_id:accountId,
      shop_id:shopId,
    });
    if(!reviewTargetIsCurrent(generation,accountId,shopId))return;
    renderReview(prepared);
  }catch(error){
    if(reviewTargetIsCurrent(generation,accountId,shopId)){
      clearReviewState('准备审核失败，请检查错误后重试。');
    }
  }finally{
    reviewRequestsInFlight-=1;
    reviewPrepare.disabled=reviewRequestsInFlight>0;
    updateReviewApprovalState();
  }
};

reviewApprove.onclick=async()=>{
  const target=selectedTarget();
  if(!target||!reviewBatch)return;
  const {accountId,shopId}=target;
  const generation=reviewGeneration;
  const batchId=reviewBatch.batch_id;
  const confirmedIds=[...reviewSamples.querySelectorAll('input[data-review-sample]:checked')]
    .map(box=>Number(box.dataset.reviewSample));
  if(!window.confirm(
    '将本批 '+String(reviewBatch.task_count)+' 个任务改为 ready，但不会提交 Ozon。确认继续？'
  ))return;
  reviewRequestsInFlight+=1;
  updateReviewApprovalState();
  try{
    const approved=await api(
      '/api/candidate-reviews/'+encodeURIComponent(batchId)+'/approve',
      'POST',
      {
        account_id:accountId,
        shop_id:shopId,
        reviewer_name:reviewerName.value,
        confirmed_sample_ids:confirmedIds,
        confirmed:true,
      },
    );
    if(
      !reviewTargetIsCurrent(generation,accountId,shopId)
      ||reviewBatch?.batch_id!==batchId
    )return;
    renderReview({...reviewBatch,...approved,task_count:approved.approved_tasks});
  }catch(error){
    if(reviewTargetIsCurrent(generation,accountId,shopId)){
      clearReviewState('审批失败，批次未变更，请重新准备。');
    }
  }finally{
    reviewRequestsInFlight-=1;
    updateReviewApprovalState();
  }
};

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
