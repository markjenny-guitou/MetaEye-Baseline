'use strict';

const form = document.getElementById('login-form');
const submit = document.getElementById('login-submit');
const errorLine = document.getElementById('login-error');
const fields = [form.elements.username, form.elements.password];

function clearError() {
  errorLine.textContent = '';
  for (const field of fields) field.removeAttribute('aria-invalid');
}

form.addEventListener('input', clearError);
form.addEventListener('submit', async (event) => {
  event.preventDefault();
  clearError();
  submit.disabled = true;
  submit.textContent = '正在登录…';
  try {
    const response = await fetch('/api/team/login', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({username: fields[0].value.trim(), password: fields[1].value})
    });
    if (response.ok) {
      location.replace('/');
      return;
    }
    const payload = await response.json();
    errorLine.textContent = typeof payload.detail === 'string' ? payload.detail : '请核对账号和密码。';
    if (response.status === 401) {
      for (const field of fields) field.setAttribute('aria-invalid', 'true');
      fields[1].select();
    }
  } catch {
    errorLine.textContent = '暂时无法连接工作台，请稍后重试。';
  } finally {
    submit.disabled = false;
    submit.textContent = '进入工作台';
  }
});
