const csrf=document.querySelector('meta[name="csrf-token"]').content, out=document.querySelector('#output');
async function api(path, method='GET', body){const r=await fetch(path,{method,headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:body?JSON.stringify(body):undefined});let data;try{data=await r.json()}catch{data={error:'请求失败，响应不可读取'}};out.textContent=JSON.stringify(data,null,2);if(!r.ok) throw new Error(data.error||'请求失败');return data}
document.querySelector('#account-form').onsubmit=e=>{e.preventDefault();api('/api/accounts','POST',Object.fromEntries(new FormData(e.target)))};
document.querySelector('#shop-form').onsubmit=e=>{e.preventDefault();api('/api/shops','POST',Object.fromEntries(new FormData(e.target)))};
document.querySelectorAll('[data-control]').forEach(b=>b.onclick=()=>api('/api/control/'+b.dataset.control,'POST',{}));
document.querySelectorAll('[data-login]').forEach(b=>b.onclick=()=>{const id=prompt('账号 ID');if(id) api('/api/accounts/'+id+'/login/'+b.dataset.login,'POST',{})});
document.querySelector('#refresh').onclick=async()=>{const [stats,makeup,history]=await Promise.all([api('/api/stats'),api('/api/makeup'),api('/api/history')]);out.textContent=JSON.stringify({stats,makeup,history},null,2)};
