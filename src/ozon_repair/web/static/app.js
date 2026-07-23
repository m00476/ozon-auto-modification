const csrf=document.querySelector('meta[name="csrf-token"]').content;
const submissionEnabled=document.querySelector('meta[name="submission-enabled"]').content==='true';
const realContractDiagnostic=document.querySelector('meta[name="real-contract-diagnostic"]')
  .content==='true';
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
const submissionStatus=document.querySelector('#submission-status');
const submissionProgress=document.querySelector('#submission-progress');
const submissionItems=document.querySelector('#submission-items');
const submissionCanary=document.querySelector('[data-submission="canary"]');
const submissionConfirm=document.querySelector('[data-submission="confirm"]');
const submissionStop=document.querySelector('[data-submission="stop"]');
const submissionBatchPreviewButton=document.querySelector('[data-submission="preview-batch"]');
const submissionBatchStartButton=document.querySelector('[data-submission="start-batch"]');
const threeItemPilotPreviewButton=document.querySelector(
  '[data-submission="preview-three-item-pilot"]'
);
const threeItemPilotStartButton=document.querySelector(
  '[data-submission="start-three-item-pilot"]'
);
const sellerApiShadowButton=document.querySelector('[data-seller-api-shadow="scan"]');
const sellerApiShadowStatus=document.querySelector('#seller-api-shadow-status');
const sellerApiShadowSummary=document.querySelector('#seller-api-shadow-summary');
const sellerApiShadowErrors=document.querySelector('#seller-api-shadow-errors');
const errorContractButton=document.querySelector('[data-error-contract-discovery="start"]');
const errorContractStatus=document.querySelector('#error-contract-status');
const errorContractSummary=document.querySelector('#error-contract-summary');
const errorContractSamples=document.querySelector('#error-contract-samples');
let candidateGeneration=0;
let candidateRequestsInFlight=0;
let shopGeneration=0;
let reviewGeneration=0;
let reviewRequestsInFlight=0;
let reviewBatch=null;
let submissionRun=null;
let submissionBatchPreview=null;
let threeItemPilotPreview=null;
let submissionPollTimer=null;
let errorContractGeneration=0;
let errorContractPollTimer=null;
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

function clearSellerApiShadow(message='账号或店铺已切换，请重新执行官方 API 影子扫描。'){
  sellerApiShadowStatus.textContent=message;
  emptyState(sellerApiShadowSummary,'尚无官方 API 影子扫描结果。');
  emptyState(sellerApiShadowErrors,'尚无规范化错误证据。');
}

function renderSellerApiShadow(detail){
  const run=detail?.run||{};
  const errors=Array.isArray(detail?.errors)?detail.errors:[];
  sellerApiShadowStatus.textContent='官方 API 影子运行 '
    +String(run.id??'—')+'：'+String(run.state??'未知');
  const metrics=document.createElement('dl');
  metrics.className='shadow-metrics';
  [
    ['列表商品',run.list_item_count],
    ['详情商品',run.info_item_count],
    ['明确错误商品',run.explicit_error_item_count],
    ['状态兜底商品',run.status_fallback_item_count],
    ['明确错误对象',run.total_error_count],
    ['仍有下一页',run.has_next_page?'是':'否'],
  ].forEach(([label,value])=>{
    const item=document.createElement('div');
    const term=document.createElement('dt');
    const description=document.createElement('dd');
    term.textContent=String(label);
    description.textContent=value===null||value===undefined?'—':String(value);
    item.append(term,description);
    metrics.append(item);
  });
  sellerApiShadowSummary.replaceChildren(metrics);
  if(!errors.length){
    emptyState(sellerApiShadowErrors,'本次扫描没有规范化错误证据。');
    return;
  }
  sellerApiShadowErrors.replaceChildren(table([
    {key:'product_id',label:'商品 ID'},
    {key:'source',label:'证据来源'},
    {key:'code',label:'错误代码'},
    {key:'field',label:'字段'},
    {key:'message',label:'错误信息'},
    {key:'status',label:'状态'},
  ],errors,'source'));
}

function clearErrorContractDiscovery(message='账号或店铺已切换，请重新开始页面错误契约发现。'){
  if(errorContractPollTimer!==null){
    clearTimeout(errorContractPollTimer);
    errorContractPollTimer=null;
  }
  errorContractButton.disabled=false;
  errorContractStatus.textContent=message;
  emptyState(errorContractSummary,'尚无页面错误契约摘要。');
  emptyState(errorContractSamples,'尚无样本比较结果。');
}

function renderErrorContractDiscovery(detail){
  const run=detail?.run||{};
  const samples=Array.isArray(detail?.samples)?detail.samples:[];
  const stageLabels={
    listening:'监听',
    filtering:'筛选',
    page_comparison:'页面对照',
    finalizing:'结束',
    finished:'结束',
  };
  errorContractStatus.textContent='页面错误契约运行 '
    +String(run.id??'—')+'：'+String(stageLabels[run.stage]??'未知阶段')
    +'（'+String(run.state??'未知')+'）';
  const metrics=document.createElement('dl');
  metrics.className='contract-metrics';
  const blockedRequest=(typeof run.blocked_request_method==='string'
    &&typeof run.blocked_request_path==='string')
    ?run.blocked_request_method+' '+run.blocked_request_path
    :null;
  const metricRows=[
    ['请求方法',run.contract_method],
    ['请求路径',run.contract_path],
    ['错误字段路径',run.response_field_path],
  ];
  if(blockedRequest!==null){
    metricRows.push(['被阻断请求',blockedRequest]);
  }
  metricRows.push(
    ['观察响应',run.observed_response_count],
    ['候选证据',run.candidate_count],
    ['有效样本',String(run.valid_sample_count??0)+'/30'],
    ['完全匹配',run.matched_count],
    ['不匹配',run.mismatch_count],
    ['页面缺失',run.missing_count],
  );
  metricRows.forEach(([label,value])=>{
    const item=document.createElement('div');
    const term=document.createElement('dt');
    const description=document.createElement('dd');
    term.textContent=String(label);
    description.textContent=value===null||value===undefined?'—':String(value);
    item.append(term,description);
    metrics.append(item);
  });
  errorContractSummary.replaceChildren(metrics);
  if(!samples.length){
    emptyState(errorContractSamples,'本次发现没有可显示的样本比较行。');
    return;
  }
  const visibleSamples=samples.map(sample=>({
    ...sample,
    interface_error_text:typeof sample.interface_error_text==='string'
      &&sample.interface_error_text.length
      ?sample.interface_error_text:'接口未提供错误文字',
    page_error_text:typeof sample.page_error_text==='string'
      &&sample.page_error_text.length
      ?sample.page_error_text:'页面未显示对应错误',
  }));
  errorContractSamples.replaceChildren(table([
    {key:'sample_order',label:'序号'},
    {key:'item_id',label:'商品 ID'},
    {key:'offer_id',label:'货号'},
    {key:'interface_error_text',label:'接口错误文字'},
    {key:'page_error_text',label:'页面错误文字'},
    {key:'comparison_result',label:'比较结果'},
  ],visibleSamples,'comparison_result'));
}

function errorContractTargetIsCurrent(generation,accountId,shopId){
  return errorContractGeneration===generation
    &&Number(accountSelect.value)===accountId
    &&Number(shopSelect.value)===shopId;
}

function errorContractIsTerminal(detail){
  return ['validated','rejected','insufficient_samples','failed']
    .includes(String(detail?.run?.state??''));
}

async function pollErrorContract(runId,generation,accountId,shopId){
  if(!errorContractTargetIsCurrent(generation,accountId,shopId))return;
  errorContractPollTimer=null;
  try{
    const detail=await api('/api/error-contract-discoveries/'+encodeURIComponent(runId));
    if(!errorContractTargetIsCurrent(generation,accountId,shopId))return;
    renderErrorContractDiscovery(detail);
    if(errorContractIsTerminal(detail)){
      errorContractButton.disabled=false;
      return;
    }
    errorContractPollTimer=setTimeout(
      ()=>pollErrorContract(runId,generation,accountId,shopId),1000
    );
  }catch{
    if(errorContractTargetIsCurrent(generation,accountId,shopId)){
      clearErrorContractDiscovery('页面错误契约进度读取失败；已停止本地轮询。');
    }
  }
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
  updateSubmissionControls();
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

async function loadCurrentReview(){
  const target=selectedTarget();
  if(!target)return;
  const {accountId,shopId}=target;
  const generation=++reviewGeneration;
  reviewRequestsInFlight+=1;
  reviewPrepare.disabled=true;
  reviewStatus.textContent='正在恢复当前店铺的审核批次…';
  try{
    const current=await api(
      '/api/candidate-reviews/current?account_id='+encodeURIComponent(accountId)
        +'&shop_id='+encodeURIComponent(shopId)
    );
    if(!reviewTargetIsCurrent(generation,accountId,shopId))return;
    if(current){
      renderReview(current);
    }else{
      clearReviewState('当前店铺暂无审核批次，请先准备抽样审核。');
    }
  }catch{
    if(reviewTargetIsCurrent(generation,accountId,shopId)){
      clearReviewState('恢复审核批次失败；提交控制保持禁用。');
    }
  }finally{
    reviewRequestsInFlight-=1;
    reviewPrepare.disabled=reviewRequestsInFlight>0;
    updateReviewApprovalState();
  }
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

function stopSubmissionPolling(){
  if(submissionPollTimer!==null){
    clearTimeout(submissionPollTimer);
    submissionPollTimer=null;
  }
}

function updateSubmissionControls(){
  const state=submissionRun?.state;
  const active=['canary_running','running','stop_requested'].includes(state);
  submissionBatchPreviewButton.disabled=!submissionEnabled
    ||realContractDiagnostic||reviewBatch?.status!=='approved'||submissionRun!==null;
  submissionBatchStartButton.disabled=!submissionEnabled
    ||realContractDiagnostic||submissionBatchPreview===null||submissionRun!==null
    ||!reviewerName.value.trim();
  threeItemPilotPreviewButton.disabled=!submissionEnabled
    ||!realContractDiagnostic||reviewBatch?.status!=='approved'||submissionRun!==null;
  threeItemPilotStartButton.disabled=!submissionEnabled
    ||!realContractDiagnostic||threeItemPilotPreview===null||submissionRun!==null
    ||!reviewerName.value.trim();
  submissionCanary.disabled=!submissionEnabled
    ||realContractDiagnostic||reviewBatch?.status!=='approved'||submissionRun!==null;
  submissionConfirm.disabled=state!=='awaiting_canary_confirmation'
    ||!reviewerName.value.trim();
  submissionStop.disabled=!active;
}

function invalidateSubmissionBatchPreview(message){
  submissionBatchPreview=null;
  if(submissionRun===null&&message){
    submissionStatus.textContent=message;
  }
  updateSubmissionControls();
}

function invalidateThreeItemPilotPreview(message){
  threeItemPilotPreview=null;
  if(submissionRun===null&&message){
    submissionStatus.textContent=message;
  }
  updateSubmissionControls();
}

function clearSubmissionState(message=submissionEnabled
  ?'请先批准候选审核批次。'
  :'提交模式未启用，当前页面不会修改 Ozon。'){
  stopSubmissionPolling();
  submissionRun=null;
  submissionBatchPreview=null;
  threeItemPilotPreview=null;
  submissionStatus.textContent=message;
  submissionProgress.textContent='尚未创建提交运行。';
  emptyState(submissionItems,'暂无提交明细。');
  updateSubmissionControls();
}

function renderSubmissionItems(items){
  if(!items.length){
    emptyState(submissionItems,'暂无提交明细。');
    return;
  }
  const wrapper=document.createElement('div');
  wrapper.className='table-scroll';
  wrapper.tabIndex=0;
  const element=document.createElement('table');
  const head=document.createElement('thead');
  const headRow=document.createElement('tr');
  ['序号','状态','商品 ID','货号','双回执','旧标题','新标题']
    .forEach(label=>headRow.append(cell('th',label)));
  head.append(headRow);
  const body=document.createElement('tbody');
  items.forEach(item=>{
    const row=document.createElement('tr');
    const itemCell=document.createElement('td');
    const link=document.createElement('a');
    link.href='https://seller.ozon.ru/app/products/'
      +encodeURIComponent(String(item.item_id))+'/edit/general-info';
    link.target='_blank';
    link.rel='noopener noreferrer';
    link.textContent=String(item.item_id);
    itemCell.append(link);
    const ack=item.update_ack===true&&item.draft_ack===true?'update ✓ / complete ✓':'—';
    row.append(
      cell('td',item.position),
      cell('td',item.state),
      itemCell,
      cell('td',item.offer_id),
      cell('td',ack),
      cell('td',item.original_name),
      cell('td',item.proposed_name),
    );
    body.append(row);
  });
  element.append(head,body);
  wrapper.append(element);
  submissionItems.replaceChildren(wrapper);
}

function submissionStateText(state){
  const labels={
    completed_with_failures:'处理完成，部分失败',
  };
  return labels[state]??String(state||'未知');
}

function renderSubmission(detail){
  const run=detail?.run||{};
  const items=Array.isArray(detail?.items)?detail.items:[];
  submissionRun=run;
  const submitted=items.filter(item=>item.state==='submitted').length;
  const failed=items.filter(item=>item.state==='failed').length;
  const uncertain=items.filter(item=>item.state==='uncertain').length;
  const pending=items.filter(item=>item.state==='pending').length;
  submissionStatus.textContent='提交运行 '+String(run.id||'—')+'：'+submissionStateText(run.state);
  submissionProgress.textContent='总数 '+String(items.length)
    +'，已提交 '+String(submitted)+'，失败 '+String(failed)
    +'，不确定 '+String(uncertain)+'，待处理 '+String(pending);
  renderSubmissionItems(items);
  updateSubmissionControls();
}

async function pollSubmission(runId){
  try{
    const detail=await api('/api/submission-runs/'+encodeURIComponent(runId));
    if(Number(detail?.run?.id)!==runId)return;
    renderSubmission(detail);
    if(['canary_running','running','stop_requested'].includes(detail.run.state)){
      submissionPollTimer=setTimeout(()=>pollSubmission(runId),1500);
    }else{
      submissionPollTimer=null;
    }
  }catch{
    submissionPollTimer=null;
    submissionStatus.textContent='读取提交状态失败，已停止轮询。';
    updateSubmissionControls();
  }
}

function startSubmissionPolling(runId){
  stopSubmissionPolling();
  submissionPollTimer=setTimeout(()=>pollSubmission(runId),300);
}

function renderReview(prepared){
  invalidateSubmissionBatchPreview('审核批次已变化，请重新预览 10 个真实提交商品。');
  invalidateThreeItemPilotPreview('审核批次已变化，请重新预览固定 3 个诊断提交商品。');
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
  updateSubmissionControls();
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
  clearSellerApiShadow();
  errorContractGeneration+=1;
  clearErrorContractDiscovery('账号已切换，页面错误契约结果已清除。');
  invalidateCandidatePreview('账号已切换，候选预览已清除。');
  invalidateReview('账号已切换，抽样审核已清除。');
  clearSubmissionState('账号已切换，提交状态已清除。');
  loadShops();
};
shopSelect.onchange=()=>{
  clearSellerApiShadow();
  errorContractGeneration+=1;
  clearErrorContractDiscovery('店铺已切换，页面错误契约结果已清除。');
  invalidateCandidatePreview('店铺已切换，候选预览已清除。');
  invalidateReview('店铺已切换，抽样审核已清除。');
  clearSubmissionState('店铺已切换，提交状态已清除。');
  void loadCurrentReview();
};
loadAccounts();

sellerApiShadowButton.onclick=async()=>{
  const target=selectedTarget();
  if(!target)return;
  if(!window.confirm(
    '该操作只读取官方 Ozon Seller API，最多 100 个商品，不会修改或提交商品。确认继续？'
  ))return;
  sellerApiShadowButton.disabled=true;
  sellerApiShadowStatus.textContent='正在读取官方 Seller API，只读且不会提交商品…';
  emptyState(sellerApiShadowSummary,'正在等待扫描摘要。');
  emptyState(sellerApiShadowErrors,'正在等待规范化错误证据。');
  try{
    const detail=await api('/api/seller-api-shadow-scans','POST',{
      account_id:target.accountId,
      shop_id:target.shopId,
      limit:100,
      confirmed:true,
    });
    renderSellerApiShadow(detail);
  }catch{
    clearSellerApiShadow('官方 API 影子扫描失败；未修改或提交 Ozon 商品。');
  }finally{
    sellerApiShadowButton.disabled=false;
  }
};

errorContractButton.onclick=async()=>{
  const target=selectedTarget();
  if(!target)return;
  if(!window.confirm(
    '该操作只读观察页面错误证据，不修改、不提交 Ozon，固定 30 个样本。确认继续？'
  ))return;
  const {accountId,shopId}=target;
  const generation=++errorContractGeneration;
  errorContractButton.disabled=true;
  errorContractStatus.textContent='正在预检；只读、不修改、不提交…';
  emptyState(errorContractSummary,'正在等待契约摘要。');
  emptyState(errorContractSamples,'正在等待 30 个样本的比较结果。');
  try{
    const detail=await api('/api/error-contract-discoveries','POST',{
      account_id:accountId,
      shop_id:shopId,
      requested_samples:30,
      confirmed:true,
    });
    if(
      !errorContractTargetIsCurrent(generation,accountId,shopId)
    )return;
    renderErrorContractDiscovery(detail);
    if(errorContractIsTerminal(detail)){
      errorContractButton.disabled=false;
      return;
    }
    const runId=Number(detail?.run?.id);
    if(!Number.isInteger(runId)||runId<=0)throw new Error('invalid discovery run');
    errorContractPollTimer=setTimeout(
      ()=>pollErrorContract(runId,generation,accountId,shopId),1000
    );
  }catch{
    if(errorContractGeneration===generation){
      clearErrorContractDiscovery('页面错误契约发现失败；未修改或提交 Ozon。');
    }
  }
};

try{reviewerName.value=localStorage.getItem(reviewerStorageKey)||''}catch{}
reviewerName.addEventListener('input',()=>{
  try{localStorage.setItem(reviewerStorageKey,reviewerName.value)}catch{}
  invalidateSubmissionBatchPreview('审核人已变化，请重新预览 10 个真实提交商品。');
  invalidateThreeItemPilotPreview('审核人已变化，请重新预览固定 3 个诊断提交商品。');
  updateReviewApprovalState();
  updateSubmissionControls();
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

threeItemPilotPreviewButton.onclick=async()=>{
  const target=selectedTarget();
  if(!target||reviewBatch?.status!=='approved'||!realContractDiagnostic)return;
  threeItemPilotPreview=null;
  threeItemPilotPreviewButton.disabled=true;
  submissionStatus.textContent='正在生成固定 3 商品诊断提交预览…';
  updateSubmissionControls();
  try{
    const preview=await api('/api/submission-runs/three-item-pilot-preview','POST',{
      account_id:target.accountId,
      shop_id:target.shopId,
      review_batch_id:reviewBatch.batch_id,
      limit:3,
      confirmed:true,
    });
    if(
      Number(accountSelect.value)!==Number(preview.account_id)
      ||Number(shopSelect.value)!==Number(preview.shop_id)
      ||Number(reviewBatch?.batch_id)!==Number(preview.review_batch_id)
    )return;
    threeItemPilotPreview=preview;
    const items=Array.isArray(preview.items)?preview.items:[];
    renderSubmissionItems(items.map(item=>({...item,state:'pending'})));
    submissionStatus.textContent='已预览 '+String(items.length)
      +' 个诊断提交商品；请逐项核对固定 3 个标题并确认审核人。';
    submissionProgress.textContent='选择摘要：'
      +String(preview.selection_digest||'').slice(0,12)+'…';
  }finally{
    updateSubmissionControls();
  }
};

threeItemPilotStartButton.onclick=async()=>{
  const target=selectedTarget();
  const preview=threeItemPilotPreview;
  const reviewer=reviewerName.value.trim();
  if(!target||!preview||!reviewer||submissionRun!==null||!realContractDiagnostic)return;
  if(!window.confirm(
    '开始 Ozon-839 固定三商品诊断提交：将顺序真实提交固定 3 个标题，且不会补充第四个商品。确认开始？'
  ))return;
  threeItemPilotStartButton.disabled=true;
  try{
    const scheduled=await api('/api/submission-runs/three-item-pilot','POST',{
      account_id:target.accountId,
      shop_id:target.shopId,
      review_batch_id:preview.review_batch_id,
      limit:3,
      reviewer_name:reviewer,
      selection_digest:preview.selection_digest,
      confirmed:true,
    });
    const runId=Number(scheduled.run_id);
    if(!Number.isInteger(runId)||runId<=0)throw new Error('invalid submission run');
    threeItemPilotPreview=null;
    submissionRun={id:runId,state:String(scheduled.state||'scheduled')};
    submissionStatus.textContent='固定 3 商品诊断提交已启动，正在读取进度。';
    startSubmissionPolling(runId);
  }finally{
    updateSubmissionControls();
  }
};

submissionBatchPreviewButton.onclick=async()=>{
  const target=selectedTarget();
  if(!target||reviewBatch?.status!=='approved')return;
  submissionBatchPreview=null;
  submissionBatchPreviewButton.disabled=true;
  submissionStatus.textContent='正在生成固定 10 商品真实提交预览…';
  updateSubmissionControls();
  try{
    const preview=await api('/api/submission-runs/batch-preview','POST',{
      account_id:target.accountId,
      shop_id:target.shopId,
      review_batch_id:reviewBatch.batch_id,
      limit:10,
      confirmed:true,
    });
    if(
      Number(accountSelect.value)!==Number(preview.account_id)
      ||Number(shopSelect.value)!==Number(preview.shop_id)
      ||Number(reviewBatch?.batch_id)!==Number(preview.review_batch_id)
    )return;
    submissionBatchPreview=preview;
    const items=Array.isArray(preview.items)?preview.items:[];
    renderSubmissionItems(items.map(item=>({...item,state:'pending'})));
    submissionStatus.textContent='已预览 '+String(items.length)
      +' 个真实提交商品；请核对标题并确认审核人。';
    submissionProgress.textContent='选择摘要：'
      +String(preview.selection_digest||'').slice(0,12)+'…';
  }finally{
    updateSubmissionControls();
  }
};

submissionBatchStartButton.onclick=async()=>{
  const target=selectedTarget();
  const preview=submissionBatchPreview;
  const reviewer=reviewerName.value.trim();
  if(!target||!preview||!reviewer||submissionRun!==null)return;
  const targetLabel='账号 '+String(target.accountId)+'，店铺 '+String(target.shopId);
  if(!window.confirm(
    '开始 '+targetLabel+' 十商品真实提交：将连续真实提交这 10 个标题；单品失败会按规则继续。确认开始？'
  ))return;
  submissionBatchStartButton.disabled=true;
  try{
    const scheduled=await api('/api/submission-runs/batch','POST',{
      account_id:target.accountId,
      shop_id:target.shopId,
      review_batch_id:preview.review_batch_id,
      limit:10,
      reviewer_name:reviewer,
      selection_digest:preview.selection_digest,
      confirmed:true,
    });
    const runId=Number(scheduled.run_id);
    if(!Number.isInteger(runId)||runId<=0)throw new Error('invalid submission run');
    submissionBatchPreview=null;
    submissionRun={id:runId,state:String(scheduled.state||'scheduled')};
    submissionStatus.textContent='10 商品真实提交已启动，正在读取进度。';
    startSubmissionPolling(runId);
  }finally{
    updateSubmissionControls();
  }
};

submissionCanary.onclick=async()=>{
  const target=selectedTarget();
  if(!target||reviewBatch?.status!=='approved')return;
  if(!window.confirm(
    '该操作会真实修改 Ozon：现在只提交 1 个金丝雀商品，确认继续？'
  ))return;
  submissionCanary.disabled=true;
  try{
    const detail=await api('/api/submission-runs/canary','POST',{
      account_id:target.accountId,
      shop_id:target.shopId,
      review_batch_id:reviewBatch.batch_id,
      confirmed:true,
    });
    renderSubmission(detail);
  }finally{
    updateSubmissionControls();
  }
};

submissionConfirm.onclick=async()=>{
  if(submissionRun?.state!=='awaiting_canary_confirmation')return;
  const runId=Number(submissionRun.id);
  const reviewer=reviewerName.value.trim();
  if(!reviewer)return;
  if(!window.confirm(
    '该操作会真实修改 Ozon：确认金丝雀正确，并顺序提交全部剩余商品？'
  ))return;
  submissionConfirm.disabled=true;
  try{
    await api('/api/submission-runs/'+encodeURIComponent(runId)+'/confirm-canary','POST',{
      reviewer_name:reviewer,
      confirmed:true,
    });
    submissionStatus.textContent='批量提交已启动，正在读取进度。';
    startSubmissionPolling(runId);
  }finally{
    updateSubmissionControls();
  }
};

submissionStop.onclick=async()=>{
  if(!submissionRun?.id)return;
  const runId=Number(submissionRun.id);
  if(!window.confirm('请求停止后，当前已点击的商品仍会等待回执落库。确认停止？'))return;
  const detail=await api('/api/submission-runs/'+encodeURIComponent(runId)+'/stop','POST');
  renderSubmission(detail);
  if(detail.run.state==='stop_requested')startSubmissionPolling(runId);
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
