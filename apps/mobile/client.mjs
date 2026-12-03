export function serverOrigin(input) {
  const url = new URL(input.trim());
  if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password
      || url.pathname !== '/' || url.search || url.hash) {
    throw Error('请输入服务器源地址');
  }
  return url.origin;
}

export function redeemTarget(origin, device, target) {
  const url = new URL(target, origin);
  const path = '/workspace/' + encodeURIComponent(device);
  if (url.origin !== origin || url.username || url.password || url.search || url.hash
      || ![path, path + '/'].includes(url.pathname)) {
    throw Error('工作区地址无效');
  }
  return origin + path;
}

function projectPath(path, project) {
  return path + (path.includes('?') ? '&' : '?') + 'project_id=' + encodeURIComponent(project);
}

export function workspace(api, store, scope) {
  const [, account, , project] = scope;
  const key = 'task:' + JSON.stringify(scope);
  const request = (path, body) => api(projectPath(path, project), body);
  const load = async () => JSON.parse(await store.getItem(key) ?? 'null');
  const save = record => store.setItem(key, JSON.stringify(record));
  let submitting = false;
  let candidates = [];

  async function snapshot(id) {
    const path = '/task/' + encodeURIComponent(id);
    const [detail, {messages}] = await Promise.all([request(path), request(path + '/history')]);
    if (detail.id !== id) throw Error('任务 ID 不匹配');
    return { detail, messages };
  }

  return {
    request,
    async create(workflow, title, description, autoStart = false) {
      if (submitting) throw Error('正在提交任务');
      submitting = true;
      try {
        if ((await load())?.pending) throw Error('请先核对待确认的任务');
        await save({ pending: {workflow, title, submittedAt: Date.now()} });
        const task = await request('/task/create', {
          workflow_id: workflow, title, description, auto_start: autoStart,
        });
        if (typeof task.id !== 'string' || !task.id) throw Error('缺少任务 ID');
        await save({id: task.id});
        return task;
      } finally {
        submitting = false;
      }
    },
    async restore(watch = () => {}) {
      const record = await load();
      if (record?.id) {
        watch(record.id);
        return snapshot(record.id);
      }
      if (record?.pending) {
        candidates = [];
        const {workflow, title, submittedAt} = record.pending;
        const {tasks} = await request('/task/list?workflow_id=' + encodeURIComponent(workflow));
        candidates = tasks.filter(task =>
          task.workflow_id === workflow && task.title === title
          && (!task.creator_id || task.creator_id === account)
          && Date.parse(task.created_at) >= submittedAt - 120_000
          && Date.parse(task.created_at) <= submittedAt + 120_000
        );
        return {pending: true, candidates};
      }
      return {};
    },
    async select(id) {
      if (submitting || !(await load())?.pending || !candidates.some(task => task.id === id)) {
        throw Error('请从待核对列表选择任务');
      }
      await save({id});
      candidates = [];
    },
  };
}
