'use strict';

window.BookAccess = (() => {
  const mePath = '/api/auth/me';
  const adminPath = '/api/admin/access';
  const identityKey = 'bookworld.access.identity';
  const signedOut = 'signed-out';
  const passwordRule = '至少 6 位，包含英文字母和数字。';
  const roles = {admin: '管理员', user: '普通用户'};
  const actions = {
    'account.bootstrap': '初始化管理员', 'account.create': '新增账号',
    'account.update': '更新账号', 'account.password.reset': '重置密码',
    'account.password.change': '修改密码', 'book_group.save': '保存图书分组',
    'project.members.save': '更新项目成员', 'project.owner.set': '移交项目负责人',
    'book.original.access': '查看完整原件', 'book.remove': '移除图书',
    'book.restore': '恢复图书', 'book.source.review': '核对原文',
    'asset.review': '核对成果', 'asset.marketing.review': '核对营销资料',
    'asset.export': '导出成果', 'project.review': '核对项目稿件',
    'project.export': '生成项目交付版本', 'project.export.download': '下载项目交付文件',
    'project.assist.download': '下载项目生成结果'
  };
  const actionsDate = new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai', dateStyle: 'medium', timeStyle: 'short'
  });
  let enabled = null;
  let user = null;
  let startPromise;
  let activeTab = 'users';
  let discardingState = false;

  function clearSavedWork(storage) {
    let cleared = false;
    for (let index = storage.length - 1; index >= 0; index--) {
      const key = storage.key(index) || '';
      if (key === identityKey || key === 'bookworld.navigation.compact') continue;
      if (key.startsWith('bookworld.') || key === 'workflowContext' ||
        key.startsWith('project-assist-scope:') || key.startsWith('marketing-source-guide-v1:')) {
        storage.removeItem(key);
        cleared = true;
      }
    }
    return cleared;
  }

  function updateStorage(storage, identity) {
    if (storage.getItem(identityKey) === identity) return false;
    const cleared = clearSavedWork(storage);
    storage.setItem(identityKey, identity);
    return cleared;
  }

  function synchronizeIdentity(identity, previousIdentity) {
    let cleared = false;
    try {
      const current = localStorage.getItem(identityKey);
      if (previousIdentity == null || !current || current === previousIdentity) {
        cleared = updateStorage(localStorage, identity);
      }
    } catch (_) {}
    try { cleared = updateStorage(sessionStorage, identity) || cleared; } catch (_) {}
    if (cleared) history.replaceState(null, '', location.href);
    return cleared;
  }

  function reloadAfterTransition() {
    discardingState = true;
    location.reload();
  }

  for (const eventName of ['beforeunload', 'pagehide']) {
    window.addEventListener(eventName, event => {
      if (discardingState) event.stopImmediatePropagation();
    }, {capture: true});
  }

  window.addEventListener('pageshow', event => {
    if (event.persisted && enabled === true) {
      document.body.classList.add('access-locked');
      reloadAfterTransition();
    }
  });

  window.addEventListener('storage', event => {
    if (event.key !== identityKey || event.storageArea !== localStorage) return;
    document.body.classList.add('access-locked');
    try {
      clearSavedWork(sessionStorage);
      sessionStorage.removeItem(identityKey);
    } catch (_) {}
    history.replaceState(null, '', location.href);
    reloadAfterTransition();
  });

  function node(tag, props = {}, ...children) {
    const element = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (value == null) continue;
      if (key === 'class') element.className = value;
      else if (['value', 'checked', 'disabled', 'hidden', 'required', 'readOnly'].includes(key)) element[key] = value;
      else element.setAttribute(key, value);
    }
    element.append(...children.filter(child => child != null));
    return element;
  }

  function button(label, onClick, className = 'btn') {
    const item = node('button', {type: 'button', class: className}, label);
    item.addEventListener('click', onClick);
    return item;
  }

  function note(text, className = 'access-note') {
    return node('p', {class: className}, text);
  }

  function nameOf(account) {
    return account?.display_name || account?.username || '';
  }

  function isActive(account) {
    return account.status === 'active';
  }

  function can(key) {
    return enabled === false || !!(user && !user.must_change_password &&
      (user.role === 'admin' || (user.effective_grants || user.grants)?.includes(key)));
  }

  function canAny(...keys) {
    return keys.flat().some(can);
  }

  async function request(path, payload) {
    const options = {headers: {Accept: 'application/json'}, cache: 'no-store'};
    if (payload !== undefined) {
      options.method = 'POST';
      options.headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify(payload);
    }
    const response = await fetch(path, options);
    const data = await response.json().catch(() => ({}));
    if (!response.ok || data.ok === false) {
      const error = new Error(data.error || `请求未完成（${response.status}）`);
      error.status = response.status;
      if (response.status === 401 && !path.startsWith('/api/auth/')) handleAuthFailure(401);
      throw error;
    }
    return data;
  }

  function field(label, input) {
    return node('label', {class: 'access-field'}, node('span', {}, label), input);
  }

  function password(name, autocomplete, validate = false) {
    const rules = validate ? {pattern: '(?=.*[A-Za-z])(?=.*[0-9]).{6,256}', title: passwordRule} : {};
    return node('input', {type: 'password', name, autocomplete, required: true, ...rules});
  }

  function feedback() {
    return node('p', {class: 'access-feedback', role: 'alert', hidden: true});
  }

  function setError(output, message) {
    output.textContent = message || '';
    output.hidden = !message;
  }

  function onSubmit(form, output, submit, work) {
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (submit.disabled) return;
      submit.disabled = true;
      setError(output);
      try {
        await work(new FormData(form));
      } catch (error) {
        setError(output, error.message);
      } finally {
        submit.disabled = false;
      }
    });
  }

  function stage(title, body) {
    document.body.classList.add('access-locked');
    const old = document.getElementById('bookAccessStage');
    const mark = document.querySelector('.brand-mark')?.cloneNode(true) || node('span', {}, '书');
    mark.setAttribute('aria-hidden', 'true');
    const card = node('section', {class: 'access-login-card', 'aria-labelledby': 'accessHeading'},
      node('div', {class: 'access-login-brand'}, mark, node('span', {}, '书世界')),
      node('h1', {id: 'accessHeading', tabindex: '-1'}, title), body);
    const page = node('main', {id: 'bookAccessStage', class: 'access-login'}, card);
    if (old) old.replaceWith(page);
    else document.body.append(page);
    card.querySelector('h1').focus();
  }

  function renderLogin() {
    const output = feedback();
    const submit = node('button', {type: 'submit', class: 'btn primary'}, '登录');
    const form = node('form', {class: 'access-form'},
      field('用户名', node('input', {name: 'username', autocomplete: 'username', required: true})),
      field('密码', password('password', 'current-password')), output, submit);
    onSubmit(form, output, submit, async data => {
      const result = await request('/api/auth/login', {username: String(data.get('username')).trim(),
        password: data.get('password')});
      if (result.user?.id) synchronizeIdentity(result.user.id);
      reloadAfterTransition();
    });
    stage('登录工作空间', form);
  }

  async function logout() {
    await request('/api/auth/logout', {});
    synchronizeIdentity(signedOut);
    reloadAfterTransition();
  }

  function renderPassword(wasForced) {
    const output = feedback();
    const submit = node('button', {type: 'submit', class: 'btn primary'}, '更新密码');
    const form = node('form', {class: 'access-form'},
      field('当前密码', password('current_password', 'current-password')),
      field('新密码', password('new_password', 'new-password', true)),
      note(passwordRule), field('确认新密码', password('confirm_password', 'new-password')), output,
      node('div', {class: 'access-actions'}, submit));
    onSubmit(form, output, submit, async data => {
      if (data.get('new_password') !== data.get('confirm_password')) throw new Error('两次输入的新密码需一致。');
      await request('/api/auth/password', {
        current_password: data.get('current_password'), new_password: data.get('new_password')
      });
      synchronizeIdentity(signedOut);
      reloadAfterTransition();
    });
    if (wasForced) {
      form.lastElementChild.append(button('退出登录', () => logout().catch(error => setError(output, error.message))));
    }
    return form;
  }

  function renderForcedPassword() {
    stage('设置新密码', node('div', {},
      note(`${nameOf(user)}，请更新临时密码后进入工作空间。`), renderPassword(true)));
  }

  function handleAuthFailure(status) {
    if (status !== 401 || enabled !== true || !user) return;
    const previousIdentity = user.id;
    user = null;
    synchronizeIdentity(signedOut, previousIdentity);
    document.querySelectorAll('dialog.access-dialog[open]').forEach(box => box.close());
    renderLogin();
  }

  async function loadSession() {
    try {
      const result = await request(mePath);
      enabled = result.enabled !== false;
      user = result.user || null;
    } catch (error) {
      if (error.status === 401) {
        enabled = true;
        user = null;
      } else {
        stage('暂时无法登录', node('div', {}, note(error.message),
          button('重新连接', async () => {
            if (await loadSession()) location.reload();
          }, 'btn primary')));
        return false;
      }
    }
    if (enabled && !user) {
      synchronizeIdentity(signedOut);
      renderLogin();
      return false;
    }
    if (enabled && synchronizeIdentity(user.id)) {
      reloadAfterTransition();
      return false;
    }
    if (user?.must_change_password) {
      renderForcedPassword();
      return false;
    }
    document.getElementById('bookAccessStage')?.remove();
    document.body.classList.remove('access-locked');
    if (enabled) addAccountNavigation();
    return true;
  }

  function start() {
    startPromise ||= loadSession();
    return startPromise;
  }

  function addAccountNavigation() {
    if (!document.getElementById('accessAdminNav')) {
      const list = document.querySelector('#navManagement .nav-management-items');
      if (list && user.role === 'admin') {
        const item = node('a', {id: 'accessAdminNav', href: '#/access-admin',
          class: 'nav-item', 'data-view': 'access-admin'},
          node('span', {class: 'ico', 'aria-hidden': 'true'}, '◎'),
          node('span', {class: 'nav-text'}, '账号管理'));
        list.prepend(item);
      }
    }
    if (document.getElementById('accessProfileNav')) return;
    const avatarText = Array.from(nameOf(user).trim())[0] || '用';
    const footer = document.querySelector('.sidebar-foot');
    footer?.querySelector('.avatar')?.replaceChildren(avatarText);
    footer?.querySelector('b')?.replaceChildren(nameOf(user));
    footer?.querySelector('small')?.replaceChildren(roles[user.role] || '普通用户');
    const profile = node('a', {id: 'accessProfileNav', class: 'access-profile-link',
      href: '#/access-profile', 'aria-label': '个人账号', title: '个人账号'},
      node('span', {class: 'access-profile-avatar', 'aria-hidden': 'true'}, avatarText),
      node('span', {class: 'access-profile-name'}, nameOf(user)));
    document.querySelector('.top-avatar')?.replaceWith(profile);
  }

  function applyNavigation() {
    if (enabled !== true || !user) return;
    document.querySelectorAll('[data-access]').forEach(element => {
      element.hidden = !canAny(element.dataset.access.trim().split(/\s+/));
    });
  }

  function guardView(view, argument, host, required = []) {
    if (enabled === null || (enabled && (!user || user.must_change_password))) return false;
    if (view === 'access-profile' && !enabled) return renderDenied(host);
    if (view === 'access-admin' && user?.role !== 'admin') return renderDenied(host);
    if (enabled && required.length && !canAny(required)) return renderDenied(host);
    return true;
  }

  function renderDenied(host) {
    if (!host) return false;
    host.replaceChildren(node('section', {class: 'access-page access-message'},
      node('h1', {}, '暂时无法访问此页面'),
      note('请联系管理员开通所需权限。'),
      node('a', {class: 'btn', href: '#/dashboard'}, '返回工作台')));
    return false;
  }

  function renderProfile(host) {
    if (!user) return renderDenied(host);
    const output = feedback();
    const profile = node('div', {class: 'access-card access-profile-card'},
      node('div', {class: 'access-section-heading'}, node('div', {},
        node('h2', {}, nameOf(user)), note(`${user.username} · ${roles[user.role] || '普通用户'}`)),
        button('退出登录', () => logout().catch(error => setError(output, error.message)))),
      output, node('h3', {}, '修改密码'), renderPassword(false));
    host.replaceChildren(node('section', {class: 'access-page'},
      node('header', {class: 'access-heading'}, node('h1', {}, '个人账号')), profile));
  }

  function dialog(title, description, contents, trigger) {
    const heading = node('h2', {id: 'accessDialogTitle'}, title);
    const body = node('div', {class: 'access-dialog-body'});
    const box = node('dialog', {class: 'access-dialog', 'aria-labelledby': 'accessDialogTitle'},
      node('header', {class: 'access-dialog-header'},
        node('div', {}, heading, description ? note(description) : null),
        button('关闭', () => box.close(), 'btn sm')),
      body);
    box.addEventListener('close', () => {
      box.remove();
      if (trigger?.isConnected) trigger.focus();
    }, {once: true});
    document.body.append(box);
    body.append(contents(() => box.close()));
    box.showModal();
    return box;
  }

  function table(headers, rows) {
    const heading = node('thead', {}, node('tr', {}, ...headers.map(label => node('th', {scope: 'col'}, label))));
    const body = node('tbody', {}, ...rows.map(columns => node('tr', {},
      ...columns.map(content => node('td', {}, content)))));
    return node('div', {class: 'access-table-wrap'}, node('table', {class: 'access-table'}, heading, body));
  }

  function choice(name, value, label, selected, description) {
    return node('label', {class: 'access-choice'},
      node('input', {type: 'checkbox', name, value, checked: selected}),
      node('span', {}, node('span', {}, label), description ? node('small', {}, description) : null));
  }

  function filterList(group, items, label) {
    if (!items.length) return node('div', {class: 'access-picker'}, note('暂无可选项。'));
    const filter = node('input', {type: 'search', placeholder: label, 'aria-label': label});
    const choices = node('div', {class: 'access-choice-list'}, ...items);
    const empty = note('没有匹配项。');
    empty.hidden = true;
    filter.addEventListener('input', () => {
      const query = filter.value.trim().toLocaleLowerCase();
      let matches = 0;
      items.forEach(item => {
        item.hidden = !item.textContent.toLocaleLowerCase().includes(query);
        if (!item.hidden) matches++;
      });
      empty.hidden = matches > 0;
    });
    return node('div', {class: 'access-picker', role: 'group', 'aria-label': group}, filter, choices, empty);
  }

  function permissionChoices(catalog, selected) {
    const categories = new Map();
    const inputs = new Map();
    for (const grant of catalog) {
      const group = grant.group || '其他能力';
      if (!categories.has(group)) categories.set(group, []);
        const item = choice('grants', grant.key, grant.label, selected.includes(grant.key), grant.description);
      categories.get(group).push(item);
      inputs.set(grant.key, item.querySelector('input'));
    }
    const groups = [...categories].map(([label, items]) =>
      node('fieldset', {class: 'access-grant-category'}, node('legend', {}, label),
        node('div', {class: 'access-choice-grid'}, ...items)));
    const grantsBox = node('div', {class: 'access-grants'}, ...groups);
    grantsBox.addEventListener('change', event => {
      const selectedKey = event.target.value;
      if (event.target.checked) {
        const pending = [selectedKey];
        const visited = new Set();
        while (pending.length) {
          const key = pending.pop();
          if (visited.has(key)) continue;
          visited.add(key);
          for (const dependency of catalog.find(grant => grant.key === key)?.dependencies || []) {
            if (inputs.has(dependency)) inputs.get(dependency).checked = true;
            pending.push(dependency);
          }
        }
      } else {
        const pending = [selectedKey];
        while (pending.length) {
          const key = pending.pop();
          for (const grant of catalog) {
            if (grant.dependencies?.includes(key) && inputs.get(grant.key).checked) {
              inputs.get(grant.key).checked = false;
              pending.push(grant.key);
            }
          }
        }
      }
    });
    return grantsBox;
  }

  function editAccount(account, data, refresh, trigger) {
    dialog(account ? '编辑账号' : '新增账号', '账号状态、功能权限与可访问图书在这里配置。', close => {
      const output = feedback();
      const submit = node('button', {type: 'submit', class: 'btn primary'}, '保存');
      const role = node('select', {name: 'role'},
        node('option', {value: 'user'}, '普通用户'), node('option', {value: 'admin'}, '管理员'));
      role.value = account?.role || 'user';
      const status = node('select', {name: 'status'}, node('option', {value: 'active'}, '启用'),
        node('option', {value: 'disabled'}, '停用'));
      status.value = account?.status || 'active';
      const grantBox = node('div', {class: 'access-form', hidden: role.value === 'admin'},
        node('h3', {}, '可用功能'), permissionChoices(data.catalog, account?.grants || []),
        node('h3', {}, '图书分组'),
        data.groups.length ? node('div', {class: 'access-choice-grid'}, ...data.groups.map(group =>
          choice('group_ids', group.id, group.name, account?.group_ids?.includes(group.id))))
          : note('还没有图书分组。可先保存账号，再在「图书分组」中创建。'));
      const adminDescription = note('管理员可以使用全部能力和图书分组，并管理账号。');
      adminDescription.hidden = role.value !== 'admin';
      role.addEventListener('change', () => {
        grantBox.hidden = role.value === 'admin';
        adminDescription.hidden = !grantBox.hidden;
      });
      const name = node('input', {name: 'username', value: account?.username, required: true,
        readOnly: !!account, autocomplete: 'off'});
      const display = node('input', {name: 'display_name', value: nameOf(account), autocomplete: 'off', required: true});
      const form = node('form', {class: 'access-form'},
        node('div', {class: 'access-fields'}, field('用户名', name), field('显示名称', display),
          field('账号类型', role), field('状态', status)),
        account ? null : field('临时密码', password('password', 'new-password', true)),
        account ? null : note(passwordRule + '用户首次登录时需设置新密码。'),
        adminDescription, grantBox, output,
        node('div', {class: 'access-actions'}, submit, button('取消', close)));
      onSubmit(form, output, submit, async values => {
        const admin = values.get('role') === 'admin';
        const payload = {
          username: values.get('username').trim(), display_name: values.get('display_name').trim(),
          role: values.get('role'), status: values.get('status'),
          grants: admin ? [] : values.getAll('grants'), group_ids: admin ? [] : values.getAll('group_ids')
        };
        if (account) {
          payload.id = account.id;
          delete payload.username;
          for (const key of ['display_name', 'role', 'status', 'grants', 'group_ids']) {
            const previous = account[key];
            const next = payload[key];
            if (Array.isArray(next)) {
              if (JSON.stringify([...next].sort()) === JSON.stringify([...(previous || [])].sort())) delete payload[key];
            } else if (previous === next) {
              delete payload[key];
            }
          }
        } else {
          payload.password = values.get('password');
        }
        await request(adminPath + '/users/save', payload);
        close();
        if (account?.id === user?.id) location.reload();
        else await refresh('账号已保存。');
      });
      return form;
    }, trigger);
  }

  function resetPassword(account, refresh, trigger) {
    dialog('重置密码', `为 ${nameOf(account)} 设置临时密码。账号现有登录会话将失效。`, close => {
      const output = feedback();
      const submit = node('button', {type: 'submit', class: 'btn primary'}, '重置密码');
      const form = node('form', {class: 'access-form'},
        field('临时密码', password('password', 'new-password', true)), note(passwordRule), output,
        node('div', {class: 'access-actions'}, submit, button('取消', close)));
      onSubmit(form, output, submit, async values => {
        await request(adminPath + '/users/reset', {id: account.id, password: values.get('password')});
        close();
        if (account.id === user?.id) location.reload();
        else await refresh('密码已重置。');
      });
      return form;
    }, trigger);
  }

  function changeAccountStatus(account, refresh, trigger) {
    const active = isActive(account);
    const label = active ? '停用账号' : '启用账号';
    dialog(label, active
      ? `停用 ${nameOf(account)} 后，该账号将退出登录。`
      : `启用 ${nameOf(account)} 后，该账号可用已有密码登录。`, close => {
      const output = feedback();
      const submit = node('button', {type: 'submit', class: 'btn primary'}, label);
      const form = node('form', {class: 'access-form'}, output,
        node('div', {class: 'access-actions'}, submit, button('取消', close)));
      onSubmit(form, output, submit, async () => {
        await request(adminPath + '/users/save', {
          id: account.id, status: active ? 'disabled' : 'active'
        });
        close();
        if (account.id === user?.id) location.reload();
        else await refresh(active ? '账号已停用。' : '账号已启用。');
      });
      return form;
    }, trigger);
  }

  function editGroup(group, data, refresh, trigger) {
    dialog(group ? '编辑图书分组' : '新建图书分组',
      '选择分组包含的图书。将分组分配给账号后，该账号可在已开通功能内使用这些图书。', close => {
        const output = feedback();
        const submit = node('button', {type: 'submit', class: 'btn primary'}, '保存');
        const choices = data.books.map(book =>
          choice('book_codes', book.code, book.book || book.title || book.code,
            group?.book_codes?.includes(book.code), book.code));
        const form = node('form', {class: 'access-form'},
          field('分组名称', node('input', {name: 'name', value: group?.name, required: true})),
          filterList('分组图书', choices, '搜索书名或书码'), output,
          node('div', {class: 'access-actions'}, submit, button('取消', close)));
        onSubmit(form, output, submit, async values => {
          const payload = {name: values.get('name').trim(), book_codes: values.getAll('book_codes')};
          if (group) payload.id = group.id;
          await request(adminPath + '/groups/save', payload);
          close();
          await refresh('图书分组已保存。');
        });
        return form;
      }, trigger);
  }

  function accountsTab(data, refresh) {
    const rows = data.users.map(account => {
      const active = isActive(account);
      const groups = data.groups.filter(group => account.group_ids?.includes(group.id));
      return [
        node('span', {class: 'access-account'}, node('strong', {}, nameOf(account)),
          node('small', {}, account.username)),
        roles[account.role] || '普通用户',
        node('span', {class: `access-status ${active ? 'is-active' : ''}`}, active ? '已启用' : '已停用'),
        account.role === 'admin' ? '全部功能 · 全部图书'
          : `${account.grants?.length || 0} 项功能 · ${groups.map(group => group.name).join('、') || '无图书分组'}`,
        node('div', {class: 'access-row-actions'},
          button('编辑', event => editAccount(account, data, refresh, event.currentTarget), 'btn sm'),
          button('重置密码', event => resetPassword(account, refresh, event.currentTarget), 'btn sm'),
          button(active ? '停用' : '启用',
            event => changeAccountStatus(account, refresh, event.currentTarget), 'btn sm'))
      ];
    });
    return node('div', {class: 'access-card'},
      node('div', {class: 'access-section-heading'}, node('h2', {}, '账号列表'),
        button('新增账号', event => editAccount(null, data, refresh, event.currentTarget), 'btn primary')),
      rows.length ? table(['账号', '类型', '状态', '已配置权限', '操作'], rows) : note('暂无账号。', 'access-empty'));
  }

  function groupsTab(data, refresh) {
    const rows = data.groups.map(group => [
      node('strong', {}, group.name), String(group.book_codes?.length || 0),
      String(data.users.filter(account => account.group_ids?.includes(group.id)).length),
      button('编辑分组', event => editGroup(group, data, refresh, event.currentTarget), 'btn sm')
    ]);
    return node('div', {class: 'access-card'},
      node('div', {class: 'access-section-heading'}, node('h2', {}, '图书分组'),
        button('新建分组', event => editGroup(null, data, refresh, event.currentTarget), 'btn primary')),
      rows.length ? table(['分组', '图书数', '已分配账号', '操作'], rows) : note('暂无图书分组。', 'access-empty'));
  }

  function auditTab(data) {
    const rows = (data.events || []).map(event => {
      const recordedAt = event.created_at || event.at;
      const time = new Date(recordedAt);
      const status = event.detail?.status?.after;
      const action = status ? (status === 'active' ? '启用账号' : '停用账号') : actions[event.action];
      return [Number.isNaN(time.getTime()) ? String(recordedAt || '—') : actionsDate.format(time),
        event.actor || event.actor_name || event.actor_id || '系统', action || event.action || '—',
        event.target || event.target_name || event.target_id || '—'];
    });
    return node('div', {class: 'access-card'},
      node('div', {class: 'access-section-heading'}, node('h2', {}, '操作日志')),
      rows.length ? table(['时间', '操作人', '操作', '对象'], rows) : note('暂无操作记录。', 'access-empty'));
  }

  async function renderAdmin(host) {
    if (user?.role !== 'admin') return renderDenied(host);
    const outlet = node('div', {});
    const status = node('p', {class: 'access-note', role: 'status', hidden: true});
    const tabs = node('nav', {class: 'access-tabs', 'aria-label': '账号管理分类'});
    host.replaceChildren(node('section', {class: 'access-page'},
      node('header', {class: 'access-heading'}, node('h1', {}, '账号管理')), tabs, status, outlet));
    let requestNumber = 0;
    const labels = {users: '账号', groups: '图书分组', audit: '操作日志'};
    const buttons = Object.entries(labels).map(([key, label]) => {
      const item = button(label, () => {
        activeTab = key;
        refresh();
      }, 'access-tab');
      item.dataset.tab = key;
      return item;
    });
    tabs.append(...buttons);
    async function refresh(message) {
      const current = ++requestNumber;
      const tab = activeTab;
      for (const item of buttons) {
        item.setAttribute('aria-current', item.dataset.tab === tab ? 'page' : 'false');
      }
      status.hidden = !message;
      status.textContent = message || '';
      outlet.replaceChildren(node('p', {class: 'access-empty', role: 'status'}, '正在加载…'));
      try {
        const data = await request(tab === 'audit' ? adminPath + '/audit' : adminPath);
        if (current !== requestNumber) return;
        outlet.replaceChildren(tab === 'audit' ? auditTab(data)
          : tab === 'groups' ? groupsTab(data, refresh) : accountsTab(data, refresh));
      } catch (error) {
        if (current !== requestNumber) return;
        outlet.replaceChildren(node('div', {class: 'access-card access-empty'},
          note(error.message), button('重试', () => refresh())));
      }
    }
    await refresh();
  }

  function transferProjectOwner(data, clickTransfer) {
    const candidates = (data.users || []).filter(account => account.id !== data.owner_id && account.status !== 'disabled');
    const select = node('select', {name: 'owner_id', required: true},
      node('option', {value: ''}, '选择账号'),
      ...candidates.map(account => node('option', {value: account.id}, `${nameOf(account)} · ${account.username}`)));
    const submit = node('button', {type: 'submit', class: 'btn', disabled: !candidates.length}, '移交负责人');
    const output = feedback();
    const form = node('form', {class: 'access-form access-owner-transfer'},
      node('h3', {}, '移交负责人'),
      note('原负责人会保留为项目成员，可在成员列表中撤销其访问。'),
      field('新负责人', select), output, submit);
    onSubmit(form, output, submit, values => clickTransfer(values.get('owner_id')));
    return form;
  }

  async function renderProjectMembers(host, pid, onSaved, message) {
    const path = '/api/access/project-members?pid=' + encodeURIComponent(pid);
    host.replaceChildren(node('p', {class: 'access-note', role: 'status'}, '正在加载项目成员…'));
    try {
      const data = await request(path);
      const accounts = data.users || [];
      const owner = accounts.find(account => account.id === data.owner_id) || data.owner;
      const memberIds = data.member_ids || [];
      if (!data.can_manage) {
        host.replaceChildren(note('项目负责人和管理员可以管理项目成员。'));
        return;
      }
      const choices = accounts.filter(account => account.id !== data.owner_id).map(account =>
        choice('member_ids', account.id, nameOf(account), memberIds.includes(account.id),
          account.username + (account.status === 'disabled' ? ' · 已停用' : '')));
      const unknownMembers = memberIds.filter(id => id !== data.owner_id && !accounts.some(account => account.id === id));
      const output = feedback();
      const submit = node('button', {type: 'submit', class: 'btn primary'}, '保存成员');
      const form = node('form', {class: 'access-form'},
        note('负责人 · ' + (nameOf(owner) || (data.owner_id ? '当前账号不可选' : '未分配'))),
        filterList('项目成员', choices, '搜索姓名或用户名'), output,
        node('div', {class: 'access-actions'}, submit));
      onSubmit(form, output, submit, async values => {
        await request(path, {pid, member_ids: [...unknownMembers, ...values.getAll('member_ids')]});
        if (onSaved) onSaved();
        else if (host.isConnected) await renderProjectMembers(host, pid);
      });
      const ownerTransfer = data.can_transfer ? transferProjectOwner(data, async ownerId => {
        await request(path, {pid, owner_id: ownerId});
        if (host.isConnected) await renderProjectMembers(host, pid, onSaved, '负责人已移交。');
      }) : null;
      const done = message ? node('p', {class: 'access-note', role: 'status'}, message) : null;
      host.replaceChildren(...[done, form, ownerTransfer].filter(Boolean));
    } catch (error) {
      host.replaceChildren(node('p', {class: 'access-feedback', role: 'alert'}, error.message));
    }
  }

  function openProjectMembers(pid, trigger) {
    return dialog('项目成员', '成员仍需具备对应的项目功能权限。', close => {
      const host = node('div', {});
      renderProjectMembers(host, pid, close);
      return host;
    }, trigger);
  }

  document.body.classList.add('access-locked');
  return {
    start, can, canAny, getUser: () => user, enabled: () => enabled === true, applyNavigation,
    guardView, renderDenied, renderAdmin, renderProfile, renderProjectMembers, openProjectMembers, handleAuthFailure
  };
})();
