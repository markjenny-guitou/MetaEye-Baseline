'use strict';

window.MetaEyeTeam = (() => {
  const byId = (id) => document.getElementById(id);
  const room = byId('team-messages');
  const current = {id: null, username: '', members: new Map(), messages: new Set(), oldest: null, feed: null};

  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  async function request(path, options) {
    const response = await fetch(path, options);
    if (response.status === 401) {
      location.replace('/login');
      throw new Error('登录已过期，请重新登录。');
    }
    if (response.status === 204) return null;
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(typeof payload.detail === 'string' ? payload.detail : '操作失败，请重试。');
    return payload;
  }

  function message(target, text, failed = false) {
    target.textContent = text;
    target.classList.toggle('team-error', failed);
  }

  function avatar(member) {
    const wrapper = element('span', '', 'team-avatar');
    if (member.avatar) {
      const image = element('img');
      image.src = member.avatar;
      image.alt = '';
      wrapper.append(image);
    } else {
      wrapper.textContent = Array.from(member.name)[0] || '员';
    }
    return wrapper;
  }

  function renderMembers(members) {
    current.members = new Map(members.map((member) => [member.id, member]));
    byId('team-members').replaceChildren(...members.map((member) => {
      const row = element('li', '', 'team-member');
      const presence = element('span', '', 'team-presence');
      const dot = element('i', '', member.online ? 'presence-dot online' : 'presence-dot');
      dot.setAttribute('aria-hidden', 'true');
      presence.append(dot, document.createTextNode(member.online ? '在线' : '离线'));
      row.append(avatar(member), element('span', member.name, 'team-member-name'), presence);
      return row;
    }));
    const own = current.members.get(current.id);
    if (own) {
      byId('edit-profile').textContent = own.name;
      byId('edit-profile').setAttribute('aria-label', `${own.name}，编辑个人资料`);
    }
    room.querySelectorAll('[data-author]').forEach((label) => {
      label.textContent = current.members.get(Number(label.dataset.author))?.name || '团队成员';
    });
  }

  function renderMessages(items, prepend = false) {
    const nearEnd = room.scrollHeight - room.scrollTop - room.clientHeight < 56;
    const originalHeight = room.scrollHeight;
    const fragment = document.createDocumentFragment();
    for (const item of items) {
      if (current.messages.has(item.id)) continue;
      current.messages.add(item.id);
      current.oldest = current.oldest === null ? item.id : Math.min(current.oldest, item.id);
      const row = element('article', '', 'team-note');
      const meta = element('div', '', 'team-note-meta');
      const name = element('strong', current.members.get(item.member)?.name || '团队成员');
      name.dataset.author = item.member;
      const time = element('time', new Date(item.created_at).toLocaleString('zh-CN', {
        month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false
      }));
      time.dateTime = item.created_at;
      meta.append(name, time);
      row.append(meta, element('p', item.text));
      fragment.append(row);
    }
    if (current.messages.size) byId('team-empty').hidden = true;
    if (prepend) {
      room.prepend(fragment);
      room.scrollTop += room.scrollHeight - originalHeight;
    } else {
      room.append(fragment);
      if (nearEnd) room.scrollTop = room.scrollHeight;
    }
  }

  function connect(after) {
    current.feed?.close();
    const feed = new EventSource(`/api/team/events?after=${after}`);
    current.feed = feed;
    feed.addEventListener('open', () => message(byId('team-connection'), '实时连接'));
    feed.addEventListener('members', (event) => renderMembers(JSON.parse(event.data)));
    feed.addEventListener('messages', (event) => renderMessages(JSON.parse(event.data)));
    feed.addEventListener('expired', () => {
      feed.close();
      location.replace('/login');
    });
    feed.addEventListener('error', () => {
      message(byId('team-connection'), '正在重连');
      if (feed.readyState === EventSource.CLOSED) request('/api/team/me').catch(() => {});
    });
  }

  byId('team-compose').addEventListener('submit', async (event) => {
    event.preventDefault();
    const input = byId('team-message');
    const text = input.value.trim();
    if (!text) return;
    const button = event.submitter;
    button.disabled = true;
    message(byId('team-feedback'), '');
    try {
      await request('/api/team/messages', {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({text})
      });
      input.value = '';
      room.scrollTop = room.scrollHeight;
      input.focus();
    } catch (error) {
      message(byId('team-feedback'), error.message, true);
    } finally {
      button.disabled = false;
    }
  });

  byId('team-earlier').addEventListener('click', async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const result = await request(`/api/team/messages?before=${current.oldest}`);
      renderMessages(result.items, true);
      button.hidden = !result.more;
    } catch (error) {
      message(byId('team-feedback'), error.message, true);
    } finally {
      button.disabled = false;
    }
  });

  byId('team-jump').addEventListener('click', () => {
    byId('team-panel').scrollIntoView({block: 'start'});
    byId('team-panel').focus({preventScroll: true});
  });

  byId('team-logout').addEventListener('click', async () => {
    try {
      await request('/api/team/logout', {method: 'POST'});
      current.feed?.close();
      location.replace('/login');
    } catch (error) {
      message(byId('team-feedback'), error.message, true);
    }
  });

  const dialog = byId('profile-dialog');
  byId('edit-profile').addEventListener('click', () => {
    const member = current.members.get(current.id);
    if (!member) return;
    byId('profile-account').value = current.username;
    byId('profile-name').value = member.name;
    byId('profile-avatar').value = '';
    byId('profile-preview').replaceChildren(avatar(member));
    message(byId('profile-feedback'), '');
    dialog.showModal();
  });
  byId('close-profile').addEventListener('click', () => dialog.close());
  byId('profile-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const button = event.submitter;
    button.disabled = true;
    try {
      const result = await request('/api/team/profile', {method: 'POST', body: new FormData(event.currentTarget)});
      renderMembers(result.members);
      dialog.close();
    } catch (error) {
      message(byId('profile-feedback'), error.message, true);
    } finally {
      button.disabled = false;
    }
  });

  const passwordDialog = byId('password-dialog');
  const passwordForm = byId('password-form');
  const passwordFeedback = byId('password-feedback');
  byId('edit-password').addEventListener('click', () => {
    dialog.close();
    message(passwordFeedback, '');
    passwordDialog.showModal();
  });
  byId('close-password').addEventListener('click', () => passwordDialog.close());
  passwordDialog.addEventListener('close', () => passwordForm.reset());
  passwordForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    const button = event.submitter;
    const next = byId('new-password').value;
    if (next !== byId('confirm-password').value) {
      message(passwordFeedback, '两次输入的新密码不一致。', true);
      byId('confirm-password').focus();
      return;
    }
    button.disabled = true;
    message(passwordFeedback, '');
    try {
      await request('/api/team/password', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({current_password: byId('current-password').value, new_password: next})
      });
      passwordForm.reset();
      message(passwordFeedback, '密码已更新。下次登录请使用新密码。');
    } catch (error) {
      message(passwordFeedback, error.message, true);
    } finally {
      button.disabled = false;
    }
  });

  async function loadTraining() {
    const list = byId('training-files');
    list.replaceChildren(element('p', '正在读取训练文件…', 'muted'));
    try {
      const result = await request('/api/training/files');
      if (!result.items.length) {
        list.replaceChildren(element('p', '还没有训练文件。', 'muted'));
        return;
      }
      const table = element('table');
      const header = table.createTHead().insertRow();
      for (const text of ['文件', '大小', '上传时间', '操作']) {
        const cell = element('th', text);
        cell.scope = 'col';
        header.append(cell);
      }
      const body = table.createTBody();
      for (const file of result.items) {
        const row = body.insertRow();
        row.insertCell().textContent = file.name;
        row.insertCell().textContent = `${(file.size / 1048576).toFixed(2)} MB`;
        row.insertCell().textContent = new Date(file.created_at).toLocaleString('zh-CN', {hour12: false});
        const link = element('a', '下载', 'text-button');
        link.href = `/api/training/files/${encodeURIComponent(file.id)}`;
        link.download = file.name;
        row.insertCell().append(link);
      }
      list.replaceChildren(table);
    } catch (error) {
      list.replaceChildren(element('p', error.message, 'team-error'));
    }
  }

  byId('training-upload').addEventListener('submit', async (event) => {
    event.preventDefault();
    const button = event.submitter;
    const feedback = byId('training-feedback');
    button.disabled = true;
    message(feedback, '正在上传…');
    try {
      await request('/api/training/files', {method: 'POST', body: new FormData(event.currentTarget)});
      event.target.reset();
      message(feedback, '上传完成。');
      await loadTraining();
    } catch (error) {
      message(feedback, error.message, true);
    } finally {
      button.disabled = false;
    }
  });

  async function start() {
    if (current.id !== null) return;
    document.body.dataset.team = 'true';
    byId('team-panel').hidden = false;
    byId('team-tools').hidden = false;
    document.querySelector('[data-nav="training"]').hidden = false;
    byId('record-policy').textContent = '本账号保留最近 90 条测试和查询记录，可导出 JSON 或 CSV。';
    try {
      const profile = await request('/api/team/me');
      current.id = profile.id;
      current.username = profile.username;
      renderMembers(profile.members);
      const history = await request('/api/team/messages');
      renderMessages(history.items);
      byId('team-empty').textContent = '暂无留言。';
      byId('team-earlier').hidden = !history.more;
      connect(history.items.at(-1)?.id || 0);
    } catch (error) {
      message(byId('team-connection'), '连接失败', true);
      message(byId('team-empty'), error.message, true);
      if (current.id !== null) connect(0);
    }
  }

  return {start, loadTraining};
})();
