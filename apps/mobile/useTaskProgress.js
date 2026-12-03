import {useEffect, useRef, useState} from 'react';
import {AppState, Platform} from 'react-native';

export default function useTaskProgress(connection, project, tasks, setResult, setError) {
  const [connected, setConnected] = useState(false);
  const refresh = useRef(async () => {});

  useEffect(() => {
    let stopped = false;
    let socket;
    let retry;
    let heartbeat;
    let pongAt;
    let taskId;
    let running;
    let dirty;

    function subscribe() {
      socket?.send(JSON.stringify({
        type: 'subscribe', project_id: project, task_ids: taskId ? [taskId] : [],
        status_only_task_ids: [], session_ids: [], channels: ['task_board'],
      }));
    }

    function watch(id) {
      if (taskId === id) return;
      taskId = id;
      if (socket?.readyState === WebSocket.OPEN) subscribe();
    }

    function update() {
      if (stopped) return;
      if (running) {
        dirty = true;
        return running;
      }
      running = (async () => {
        do {
          dirty = false;
          try {
            const next = await tasks.restore(watch);
            if (!stopped && !dirty) setResult(next);
          } catch (error) {
            if (!stopped) setError(error.message);
          }
        } while (dirty && !stopped);
      })().finally(() => { running = undefined; });
      return running;
    }

    function open() {
      if (stopped || AppState.currentState === 'background') return;
      clearTimeout(retry);
      const next = connection.connect(project, WebSocket, Platform.OS === 'android');
      socket = next;
      next.onopen = () => {
        if (socket !== next || stopped) return;
        setConnected(true);
        subscribe();
        void update();
        pongAt = Date.now();
        heartbeat = setInterval(() => {
          if (Date.now() - pongAt > 18_000) next.close();
          else next.send(JSON.stringify({type: 'ping', nonce: String(Date.now())}));
        }, 6_000);
      };
      next.onmessage = event => {
        if (socket !== next || stopped) return;
        let message;
        try { message = JSON.parse(event.data); } catch { return; }
        if (message.type === 'pong') pongAt = Date.now();
        if (message.project_id === project && taskId && message.task_id === taskId) void update();
      };
      next.onerror = () => next.close();
      next.onclose = () => {
        if (socket !== next || stopped) return;
        clearInterval(heartbeat);
        setConnected(false);
        retry = setTimeout(async () => {
          await update();
          open();
        }, 2_000);
      };
    }

    function close() {
      clearTimeout(retry);
      clearInterval(heartbeat);
      const previous = socket;
      socket = undefined;
      previous?.close();
      setConnected(false);
    }

    refresh.current = update;
    open();
    void update();
    const app = AppState.addEventListener('change', state => {
      if (state === 'active') {
        close();
        open();
        void update();
      } else if (state === 'background') close();
    });

    return () => {
      stopped = true;
      app.remove();
      close();
    };
  }, [connection, project, tasks, setResult, setError]);

  return {connected, refresh};
}
