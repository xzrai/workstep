import {redeemTarget, serverOrigin} from './client.mjs';

class HttpError extends Error {
  constructor(status, message) {
    super(message || `请求失败（${status}）`);
    this.status = status;
  }
}

export function gateway(input, fetch) {
  const origin = serverOrigin(input);

  async function send(url, options = {}) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 15_000);
    try {
      return await fetch(url, {
      ...options,
      credentials: 'include',
      redirect: 'manual',
      signal: controller.signal,
      headers: {Origin: origin, ...options.headers},
      });
    } finally {
      clearTimeout(timeout);
    }
  }

  async function json(url, body, headers) {
    const response = await send(url, body === undefined ? {headers} : {
      method: 'POST', body: JSON.stringify(body),
      headers: {'Content-Type': 'application/json', ...headers},
    });
    const data = await response.json().catch(() => null);
    if (!response.ok) throw new HttpError(response.status, typeof data?.detail === 'string' ? data.detail : undefined);
    if (!data) throw Error('服务器响应无效');
    return data;
  }

  const platform = (path, body, headers) => json(origin + '/api' + path, body, headers);
  const session = () => platform('/auth/session');
  return {
    origin,
    session,
    login: (username, password) => platform('/auth/login', {username, password}),
    logout: csrf => platform('/auth/logout', {}, {'X-CSRF-Token': csrf}),
    async entries() {
      const [{devices}, {projects}] = await Promise.all([platform('/devices'), platform('/projects')]);
      return [
        ...devices.map(device => ({...device, device: device.id, type: 'devices'})),
        ...projects.map(project => ({...project, device: project.device_id, type: 'projects'})),
      ];
    },
    async enter(account, entry) {
      const device = encodeURIComponent(entry.device);
      const prefix = origin + '/workspace/' + device + '/api';
      let renewal;
      let wsCookie;
      const remote = suffix => json(prefix + '/remote/session' + suffix);
      const assertScope = value => {
        if (value.user_id !== account || value.device_id !== entry.device
            || (entry.type === 'devices' && value.workspace_scope !== 'device')) {
          throw Error('工作区身份已变更');
        }
        return value;
      };
      async function redeem() {
        if (!renewal) renewal = (async () => {
          if ((await session()).user?.id !== account) throw Error('网关账号已变更');
          const {url, ticket} = await platform('/' + entry.type + '/' + encodeURIComponent(entry.id) + '/access');
          const response = await send(redeemTarget(origin, entry.device, url) + '/api/remote/redeem', {
            method: 'POST', body: 'ticket=' + encodeURIComponent(ticket),
            headers: {'Content-Type': 'application/x-www-form-urlencoded'},
          });
          if (response.status !== 303) throw new HttpError(response.status);
          wsCookie = response.headers.get('set-cookie')
            ?.match(/(?:^|[\s,])(workstep_remote_ws_session=[^;,\s]+)/i)?.[1];
          return assertScope(await remote(''));
        })().finally(() => { renewal = undefined; });
        return renewal;
      }

      const scope = await redeem();
      const read = async operation => {
        try {
          return await operation();
        } catch (error) {
          if (error.status !== 401) throw error;
          await redeem();
          return operation();
        }
      };
      const projectScope = async id => {
        const query = '?project_id=' + encodeURIComponent(id);
        const value = assertScope(await read(() => remote(query)));
        if (value.host_project_id !== id) throw Error('项目授权已变更');
        return value;
      };
      const projects = scope.workspace_scope === 'device'
        ? (await read(() => json(prefix + '/project/list'))).projects
        : await Promise.all((scope.projects?.length ? scope.projects : [scope]).map(async grant => {
          const id = grant.host_project_id;
          const summary = await read(() => json(prefix + '/project/' + encodeURIComponent(id) + '/summary'));
          return {...summary, id, name: grant.name || summary.name || id};
        }));
      return {
        projects,
        projectScope,
        api(path, body, headers) {
          return body === undefined
            ? read(() => json(prefix + path))
            : json(prefix + path, body, headers);
        },
        connect(project, WebSocket, needsExplicitCookie) {
          const url = origin.replace(/^http/, 'ws') + '/ws/workspace/' + device + '?project_id=' + encodeURIComponent(project);
          const headers = {Origin: origin};
          // React Native Android's WebSocket cookie lookup omits the request path.
          if (needsExplicitCookie && wsCookie) headers.Cookie = wsCookie;
          return new WebSocket(url, undefined, {headers});
        },
      };
    },
  };
}
