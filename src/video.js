const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function waitIceGathering(pc, timeout = 1800) {
  if (pc.iceGatheringState === 'complete') return;
  await new Promise((resolve) => {
    const finish = () => {
      clearTimeout(timer);
      pc.removeEventListener('icegatheringstatechange', check);
      resolve();
    };
    const check = () => {
      if (pc.iceGatheringState === 'complete') finish();
    };
    const timer = setTimeout(finish, timeout);
    pc.addEventListener('icegatheringstatechange', check);
  });
}

class StreamPlayer {
  constructor(stream, video, placeholder, onState) {
    this.stream = stream;
    this.video = video;
    this.placeholder = placeholder;
    this.onState = onState;
    this.pc = null;
    this.controller = null;
    this.reconnectTimer = null;
    this.watchdog = null;
    this.lastProgress = -1;
    this.lastFrameAt = 0;
    this.lastFrameMediaTime = null;
    this.attempt = 0;
    this.mode = 'whep';
    this.state = 'connecting';
    this.statusMessage = '';
    this.stopped = false;
    this.video.muted = true;
    this.video.playsInline = true;
    this.video.autoplay = true;
    this.video.addEventListener('playing', () => this.setState(this.mode === 'hls' ? 'fallback' : 'live'));
    this.video.addEventListener('error', () => {
      if (!this.stopped && this.mode === 'hls') this.handleFailure(new Error('视频播放器错误'));
    });
  }

  setState(state, message = '') {
    if (this.stopped) return;
    this.state = state;
    this.statusMessage = message;
    this.video.dataset.state = state;
    this.placeholder.dataset.state = state;
    this.placeholder.textContent = message || ({
      connecting: '连接中…', live: '', offline: '信号中断 · 3 秒后重连',
      fallback: 'HLS 兜底播放', error: '播放失败 · 自动重连',
    })[state] || '';
    this.onState?.(this);
  }

  async start() {
    if (this.stopped) return;
    this.attempt += 1;
    this.mode = 'whep';
    this.setState('connecting', this.stream.online ? '连接中…' : '按需启动测试源…');
    this.teardown();
    this.lastFrameAt = performance.now();
    const pc = new RTCPeerConnection({ iceServers: [] });
    this.pc = pc;
    this.controller = new AbortController();
    pc.addTransceiver('video', { direction: 'recvonly' });
    pc.addTransceiver('audio', { direction: 'recvonly' });
    pc.ontrack = (event) => {
      if (this.stopped) return;
      const stream = event.streams[0] || new MediaStream([event.track]);
      this.video.srcObject = stream;
      this.video.play().catch((error) => {
        if (this.stopped || this.pc !== pc || error.name === 'AbortError') return;
        this.scheduleReconnect(`浏览器拒绝播放：${error.name}${error.message ? ` · ${error.message}` : ''}`);
      });
    };
    pc.onconnectionstatechange = () => {
      if (this.stopped) return;
      if (pc.connectionState === 'connected') this.startWatchdog();
      else if (pc.connectionState === 'failed') this.handleFailure(new Error('WebRTC 连接失败'));
    };
    pc.oniceconnectionstatechange = () => {
      if (!this.stopped && pc.iceConnectionState === 'failed') this.handleFailure(new Error('ICE 连接失败'));
    };
    try {
      const offer = await pc.createOffer();
      await pc.setLocalDescription(offer);
      await waitIceGathering(pc);
      const timeout = setTimeout(() => this.controller?.abort(), 7000);
      const response = await fetch(this.stream.whep, {
        method: 'POST',
        headers: { 'Content-Type': 'application/sdp', Accept: 'application/sdp' },
        body: pc.localDescription.sdp,
        signal: this.controller.signal,
      });
      clearTimeout(timeout);
      if (!response.ok) throw new Error(`WHEP HTTP ${response.status}`);
      const answer = await response.text();
      if (this.stopped) return;
      await pc.setRemoteDescription({ type: 'answer', sdp: answer });
      this.startWatchdog();
    } catch (error) {
      if (!this.stopped) this.handleFailure(error);
    }
  }

  startWatchdog() {
    if (this.watchdog || this.stopped) return;
    this.lastProgress = -1;
    const check = () => {
      if (this.stopped || this.mode !== 'whep') return;
      const progress = this.video.currentTime;
      this.lastFrameMediaTime = this.video.currentTime;
      if (progress !== this.lastProgress) {
        this.lastProgress = progress;
        this.lastFrameAt = performance.now();
      }
      if (performance.now() - this.lastFrameAt > 2000) this.scheduleReconnect('超过 2 秒无新画面');
    };
    check();
    this.watchdog = setInterval(check, 500);
  }

  updateStream(stream) {
    const wasOnline = this.stream.online;
    this.stream = stream;
    if (wasOnline && !stream.online && (this.state === 'live' || this.state === 'fallback')) {
      this.scheduleReconnect('媒体源已停止');
    }
  }

  scheduleReconnect(reason) {
    if (this.stopped || this.reconnectTimer || this.state === 'offline') return;
    this.setState('offline', `${reason} · 3 秒后重连`);
    const elapsed = this.lastFrameAt ? performance.now() - this.lastFrameAt : 0;
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      this.start();
    }, Math.max(0, 3000 - elapsed));
  }

  handleFailure(error) {
    if (this.stopped || this.reconnectTimer) return;
    if (this.mode === 'whep' && this.stream.hls && this.video.canPlayType('application/vnd.apple.mpegurl')) {
      this.startHls();
      return;
    }
    this.setState('error', `${error.message} · 3 秒后重连`);
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      this.start();
    }, 3000);
  }

  startHls() {
    this.teardown();
    this.mode = 'hls';
    this.setState('connecting', 'WebRTC 不可用 · 切换 HLS…');
    this.video.src = this.stream.hls;
    this.video.load();
    this.video.play().catch(() => this.scheduleReconnect('HLS 播放失败'));
  }

  teardown() {
    clearInterval(this.watchdog);
    this.watchdog = null;
    this.controller?.abort();
    this.controller = null;
    if (this.pc) {
      this.pc.ontrack = null;
      this.pc.onconnectionstatechange = null;
      this.pc.oniceconnectionstatechange = null;
      this.pc.close();
      this.pc = null;
    }
    this.video.pause();
    this.video.srcObject = null;
    this.video.removeAttribute('src');
    this.video.load();
  }

  stop() {
    this.stopped = true;
    clearTimeout(this.reconnectTimer);
    this.reconnectTimer = null;
    this.teardown();
  }

  snapshot() {
    return {
      id: this.stream.id,
      state: this.state,
      mode: this.mode,
      attempt: this.attempt,
      lastFrameAgeMs: this.lastFrameAt ? Math.round(performance.now() - this.lastFrameAt) : null,
      readyState: this.video.readyState,
      connectionState: this.pc?.connectionState || null,
      message: this.statusMessage,
      lastFrameMediaTime: this.lastFrameMediaTime,
    };
  }
}

export class VideoWall {
  constructor(root, token = '') {
    this.root = root;
    this.grid = root.querySelector('#video-grid');
    this.summary = root.querySelector('#video-summary');
    this.token = token;
    this.streams = [];
    this.players = new Map();
    this.cards = new Map();
    this.events = [];
    this.expandedId = null;
    this.stopped = false;
    this.backdrop = document.createElement('div');
    this.backdrop.className = 'video-backdrop hidden';
    this.backdrop.addEventListener('click', () => this.collapse());
    document.body.appendChild(this.backdrop);
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') this.collapse();
    });
  }

  log(message, stream = '') {
    this.events.unshift({ at: new Date().toISOString(), stream, message });
    this.events = this.events.slice(0, 100);
  }

  async start() {
    await this.refreshStreams();
    if (this.stopped) return;
    this.timer = setInterval(() => this.refreshStreams(), 1000);
  }

  async refreshStreams() {
    try {
      const response = await fetch('/api/video/streams', {
        cache: 'no-store',
        headers: { Accept: 'application/json', ...(this.token ? { Authorization: `Bearer ${this.token}` } : {}) },
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const streams = await response.json();
      if (!Array.isArray(streams)) throw new Error('视频流响应格式错误');
      if (this.stopped) return;
      this.streams = streams;
      this.syncCards();
      this.updateSummary();
    } catch (error) {
      this.log(`视频服务连接失败：${error.message}`);
      this.summary.textContent = '视频服务重连中…';
      if (!this.timer) this.timer = setInterval(() => this.refreshStreams(), 3000);
    }
  }

  syncCards() {
    const ids = new Set(this.streams.map((stream) => stream.id));
    for (const [id, card] of this.cards) {
      if (!ids.has(id)) {
        this.players.get(id)?.stop();
        card.remove();
        this.cards.delete(id);
        this.players.delete(id);
      }
    }
    for (const stream of this.streams) {
      let card = this.cards.get(stream.id);
      if (!card) {
        card = this.createCard(stream);
        this.cards.set(stream.id, card);
        this.grid.appendChild(card);
        const player = new StreamPlayer(stream, card.querySelector('video'), card.querySelector('.video-placeholder'), (item) => {
          card.dataset.state = item.state;
          card.querySelector('.video-state').textContent = ({
            connecting: '连接中', live: '在线', offline: '断流重连', fallback: 'HLS', error: '重连中',
          })[item.state] || item.state;
          this.log(item.statusMessage ? `${item.state}: ${item.statusMessage}` : item.state, item.stream.id);
          this.updateSummary();
        });
        this.players.set(stream.id, player);
        player.start();
      } else {
        const player = this.players.get(stream.id);
        player.updateStream(stream);
        card.querySelector('.video-name').textContent = stream.name;
        card.dataset.online = String(Boolean(stream.online));
      }
    }
  }

  createCard(stream) {
    const card = document.createElement('article');
    card.className = 'video-tile';
    card.dataset.id = stream.id;
    card.dataset.online = String(Boolean(stream.online));
    card.dataset.state = 'connecting';
    card.innerHTML = '<video muted playsinline autoplay></video><div class="video-head"><span class="video-name"></span><span class="video-state">连接中</span></div><div class="video-placeholder">连接中…</div><button class="video-expand" type="button" aria-label="放大视频">放大</button>';
    card.querySelector('.video-name').textContent = stream.name;
    card.querySelector('.video-expand').addEventListener('click', (event) => {
      event.stopPropagation();
      this.expandedId === stream.id ? this.collapse() : this.expand(stream.id);
    });
    card.addEventListener('click', () => this.expandedId === stream.id ? this.collapse() : this.expand(stream.id));
    return card;
  }

  expand(id) {
    const card = this.cards.get(id);
    if (!card) return;
    this.collapse();
    this.expandedId = id;
    card.classList.add('expanded');
    card.querySelector('.video-expand').textContent = '还原';
    this.backdrop.classList.remove('hidden');
    document.body.classList.add('video-expanded');
    this.log('放大', id);
  }

  collapse() {
    if (!this.expandedId) return;
    const card = this.cards.get(this.expandedId);
    card?.classList.remove('expanded');
    if (card) card.querySelector('.video-expand').textContent = '放大';
    this.expandedId = null;
    this.backdrop.classList.add('hidden');
    document.body.classList.remove('video-expanded');
    this.log('还原');
  }

  updateSummary() {
    const states = [...this.players.values()].map((player) => player.snapshot());
    const live = states.filter((item) => item.state === 'live' || item.state === 'fallback').length;
    this.summary.textContent = `${live}/${this.streams.length || 4} 路播放 · WHEP 优先`;
  }

  snapshots() {
    return [...this.players.values()].map((player) => player.snapshot());
  }

  stop() {
    this.stopped = true;
    clearInterval(this.timer);
    for (const player of this.players.values()) player.stop();
    this.players.clear();
    this.cards.clear();
    this.backdrop.remove();
  }
}

export function mountVideoWall(root, token = '') {
  const wall = new VideoWall(root, token);
  window.__video = wall;
  wall.start();
  return wall;
}
