import React, {useEffect, useMemo, useRef, useState} from 'react';
import {ActivityIndicator, Pressable, ScrollView, StyleSheet, Switch, Text, TextInput, View} from 'react-native';
import {SafeAreaProvider, SafeAreaView} from 'react-native-safe-area-context';
import AsyncStorage from '@react-native-async-storage/async-storage';
import {fetch} from 'expo/fetch';
import {workspace} from './client.mjs';
import {gateway} from './gateway.mjs';
import useTaskProgress from './useTaskProgress';

const savedWorkspace = 'active-workspace';

function Button({label, onPress, disabled, primary}) {
  return <Pressable accessibilityRole="button" accessibilityLabel={label} onPress={onPress} disabled={disabled}
    style={[styles.button, primary && styles.primary, disabled && styles.disabled]}>
    <Text style={primary ? styles.onAccent : styles.text}>{label}</Text>
  </Pressable>;
}

function Field({label, ...props}) {
  return <View style={styles.field}>
    <Text style={styles.text}>{label}</Text>
    <TextInput accessibilityLabel={label} placeholder={label} placeholderTextColor="#6e6e73" style={styles.input} {...props} />
  </View>;
}

function useOperation() {
  const active = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function run(operation) {
    if (active.current) return;
    active.current = true;
    setBusy(true);
    setError('');
    try { await operation(); }
    catch (failure) { setError(failure.message); }
    finally {
      setBusy(false);
      active.current = false;
    }
  }
  return {run, busy, error, setError};
}

function TaskScreen({current, leave}) {
  const {service, account, entry, connection, project} = current;
  const tasks = useMemo(() => workspace(connection.api, AsyncStorage, [
    service.origin, account, entry.device, project.id,
  ]), [current]);
  const [result, setResult] = useState(null);
  const [workflows, setWorkflows] = useState([]);
  const [workflow, setWorkflow] = useState('');
  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [autoStart, setAutoStart] = useState(false);
  const [authorization, setAuthorization] = useState(null);
  const {run, busy, error, setError} = useOperation();
  const {connected, refresh} = useTaskProgress(connection, project.id, tasks, setResult, setError);
  const allows = (scope, permission) => scope && (scope.workspace_scope === 'device'
    || (scope.access_level === 'edit' && scope.task_create
      && (!scope.permissions || scope.permissions.includes(permission))));
  const canCreate = allows(authorization, 'task.create');
  const canStart = allows(authorization, 'task.start_on_create');

  useEffect(() => {
    let active = true;
    Promise.all([connection.projectScope(project.id), tasks.request('/workflow/list')]).then(([scope, data]) => {
      if (!active) return;
      setAuthorization(scope);
      setWorkflows(data.workflows);
      if (data.workflows.length === 1) setWorkflow(data.workflows[0].id);
    }).catch(error => { if (active) setError(error.message); });
    return () => { active = false; };
  }, [connection, project, tasks, setError]);

  async function create() {
    const scope = await connection.projectScope(project.id);
    setAuthorization(scope);
    if (!allows(scope, 'task.create') || (autoStart && !allows(scope, 'task.start_on_create'))) {
      throw Error('当前项目权限不足');
    }
    try {
      const detail = await tasks.create(workflow, title.trim(), description.trim(), autoStart);
      setResult({detail});
      setTitle('');
      setDescription('');
    } finally {
      await refresh.current();
    }
  }

  const detail = result?.detail;
  return <>
    <View style={styles.row}>
      <Text style={styles.heading}>{project.name || project.id}</Text>
      <Button label="返回工作区" disabled={busy} onPress={leave} />
    </View>
    <View style={styles.row}>
      <Text style={styles.muted}>{connected ? '已连接' : '正在连接'}</Text>
      <Button label="刷新" disabled={busy} onPress={() => run(() => refresh.current())} />
    </View>
    {error ? <Text accessibilityRole="alert" style={styles.error}>{error}</Text> : null}
    {result?.pending ? <View style={styles.card}>
      <Text style={styles.heading}>待核对的任务</Text>
      {result.candidates.length === 0 ? <Text style={styles.muted}>暂无匹配任务</Text> : result.candidates.map(task =>
        <View style={styles.field} key={task.id}>
          <Text selectable style={styles.text}>{task.title} · {task.id}</Text>
          <Text style={styles.muted}>{[task.creator_name || task.creator_username, new Date(task.created_at).toLocaleString()].filter(Boolean).join(' · ')}</Text>
          <Button label="确认为本次任务" disabled={busy} onPress={() => run(async () => {
            await tasks.select(task.id);
            await refresh.current();
          })} />
        </View>)}
    </View> : null}
    {detail ? <View style={styles.card}>
      <Text style={styles.heading}>{detail.title}</Text>
      <Text selectable style={styles.text}>{detail.id}</Text>
      <Text style={styles.text}>{detail.status}</Text>
      {detail.active_workflow_run_id ? <Text selectable style={styles.muted}>{detail.active_workflow_run_id}</Text> : null}
      {detail.steps?.map(step => <Text style={styles.text} key={step.step_key}>{step.name || step.step_key} · {step.status}</Text>)}
      {result.messages?.length ? <Text style={styles.muted}>历史消息 {result.messages.length} 条</Text> : null}
    </View> : null}
    {canCreate && result && !result.pending ? <View style={styles.card}>
      <Text style={styles.heading}>新建任务</Text>
      <Text style={styles.text}>工作流</Text>
      {workflows.map(item => <Button key={item.id} label={(workflow === item.id ? '✓ ' : '') + (item.name || item.id)}
        disabled={busy} onPress={() => setWorkflow(item.id)} />)}
      <Field label="任务标题" value={title} onChangeText={setTitle} editable={!busy} />
      <Field label="描述" value={description} onChangeText={setDescription} editable={!busy} multiline />
      {canStart ? <View style={styles.row}>
        <Text style={styles.text}>立即启动</Text>
        <Switch accessibilityLabel="立即启动" value={autoStart} onValueChange={setAutoStart} disabled={busy} />
      </View> : null}
      <Button label="创建任务" primary disabled={!workflow || !title.trim() || busy} onPress={() => run(create)} />
    </View> : null}
    {busy ? <ActivityIndicator /> : null}
  </>;
}

export default function App() {
  const [address, setAddress] = useState('');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [login, setLogin] = useState(null);
  const [selection, setSelection] = useState(null);
  const [current, setCurrent] = useState(null);
  const {run, busy, error} = useOperation();

  async function inspect(service, identity) {
    const entries = await service.entries();
    const account = identity.user.id;
    setLogin({service, account, entries, csrf: identity.csrf_token});
    const saved = JSON.parse(await AsyncStorage.getItem(savedWorkspace) ?? 'null');
    if (saved?.origin !== service.origin || saved.account !== account) return;
    const entry = entries.find(entry => entry.type === saved.type && entry.id === saved.entry && entry.device === saved.device);
    if (!entry) return;
    const connection = await service.enter(account, entry);
    setSelection({entry, connection});
    const project = connection.projects.find(project => project.id === saved.project);
    if (project) {
      await connection.projectScope(project.id);
      setCurrent({service, account, entry, connection, project});
    }
  }

  useEffect(() => {
    void run(async () => {
      const saved = JSON.parse(await AsyncStorage.getItem(savedWorkspace) ?? 'null');
      if (!saved) return;
      setAddress(saved.origin);
      const service = gateway(saved.origin, fetch);
      try {
        await inspect(service, await service.session());
      } catch (error) {
        if (error.status !== 401) throw error;
      }
    });
  }, []);

  return <SafeAreaProvider><SafeAreaView style={styles.page}>
    <View style={styles.header}><Text style={styles.heading}>WorkStep</Text></View>
    <ScrollView contentContainerStyle={styles.content} keyboardShouldPersistTaps="handled">
      {current ? <TaskScreen current={current} leave={() => setCurrent(null)} /> : <>
        {error ? <Text accessibilityRole="alert" style={styles.error}>{error}</Text> : null}
        {!login ? <View style={styles.card}>
          <Text style={styles.heading}>网关登录</Text>
          <Field label="网关地址" value={address} onChangeText={setAddress} autoCapitalize="none" keyboardType="url" />
          <Field label="账号" value={username} onChangeText={setUsername} autoCapitalize="none" />
          <Field label="密码" value={password} onChangeText={setPassword} secureTextEntry />
          <Button label="登录" primary disabled={busy || !address.trim() || !username.trim() || !password}
            onPress={() => run(async () => {
              const service = gateway(address, fetch);
              if (!__DEV__ && !service.origin.startsWith('https://')) throw Error('请输入 HTTPS 网关地址');
              const identity = await service.login(username.trim(), password);
              setPassword('');
              await inspect(service, identity);
            })} />
        </View> : <View style={styles.card}>
          <View style={styles.row}>
            <Text style={styles.heading}>{selection ? '选择项目' : '选择工作区'}</Text>
            <Button label={selection ? '返回' : '退出登录'} disabled={busy}
              onPress={selection ? () => setSelection(null) : () => run(async () => {
                await login.service.logout(login.csrf);
                await AsyncStorage.removeItem(savedWorkspace);
                setLogin(null);
              })} />
          </View>
          {selection ? selection.connection.projects.map(project =>
            <Button key={project.id} label={project.name || project.id} disabled={busy} onPress={() => run(async () => {
              const {entry, connection} = selection;
              await connection.projectScope(project.id);
              await AsyncStorage.setItem(savedWorkspace, JSON.stringify({
                origin: login.service.origin, account: login.account, device: entry.device,
                type: entry.type, entry: entry.id, project: project.id,
              }));
              setCurrent({service: login.service, account: login.account, entry, connection, project});
            })} />) : login.entries.map(entry =>
            <Button key={entry.type + entry.id} label={(entry.type === 'devices' ? '设备 · ' : '项目 · ') + entry.name}
              disabled={busy} onPress={() => run(async () => {
                setSelection({entry, connection: await login.service.enter(login.account, entry)});
              })} />)}
        </View>}
        {busy ? <ActivityIndicator /> : null}
      </>}
    </ScrollView>
  </SafeAreaView></SafeAreaProvider>;
}

const styles = StyleSheet.create({
  page: {flex: 1, backgroundColor: '#ffffff'},
  header: {height: 48, justifyContent: 'center', paddingHorizontal: 16, borderBottomWidth: 1, borderColor: '#eeeef0'},
  content: {width: '100%', maxWidth: 600, alignSelf: 'center', padding: 16, gap: 12},
  card: {backgroundColor: '#f5f5f7', borderWidth: 1, borderColor: '#d2d2d7', borderRadius: 12, padding: 16, gap: 12},
  heading: {fontSize: 18, fontWeight: '600', color: '#1d1d1f', flexShrink: 1},
  text: {fontSize: 14, color: '#1d1d1f'},
  muted: {fontSize: 14, color: '#6e6e73'},
  error: {fontSize: 14, color: '#b42318'},
  input: {fontSize: 16, minHeight: 32, borderWidth: 1, borderColor: '#d2d2d7',
    borderRadius: 8, backgroundColor: '#ffffff', color: '#1d1d1f', paddingHorizontal: 8, paddingVertical: 4},
  field: {gap: 4},
  button: {minHeight: 44, borderWidth: 1, borderColor: '#d2d2d7', borderRadius: 10,
    justifyContent: 'center', alignItems: 'center', paddingHorizontal: 12},
  primary: {backgroundColor: '#0071e3', borderColor: '#0071e3'},
  onAccent: {fontSize: 14, color: '#ffffff', fontWeight: '600'},
  disabled: {opacity: 0.5},
  row: {flexDirection: 'row', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 8},
});
