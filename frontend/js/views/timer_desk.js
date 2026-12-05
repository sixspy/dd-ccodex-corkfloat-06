const ViewTimerDesk = {
  props: ["canWrite"],
  data() {
    return {
      valves: [],
      timers: [],
      anomalies: [],
      gate: [],
      err: "",
      msg: "",
      st: { timer_code: "", valve_code: "", steam_batch_id: null, blank_id: null, minutes: 45, mode: "direct", note: "" },
    };
  },
  async mounted() {
    await this.load();
  },
  methods: {
    async load() {
      try {
        const [v, t, a, g] = await Promise.all([
          CorkApi.valves(),
          CorkApi.timers(),
          CorkApi.timerAnomalies(),
          CorkApi.timerGate(),
        ]);
        this.valves = v.items || [];
        this.timers = t.items || [];
        this.anomalies = a.items || [];
        this.gate = g.items || [];
        this.err = "";
      } catch (e) {
        this.err = e.message;
      }
    },
    pick(v) {
      this.st.valve_code = v.valve_code;
    },
    async start() {
      if (!this.canWrite) return;
      try {
        const r = await CorkApi.timerStart(this.st);
        // 乙：queued 时后端未创建计时主行，页面不得自行渲染「计时中」。
        this.msg = r.queued
          ? `阀反馈断线，启动请求已入拦截匣：${r.item.reason}`
          : `计时已开：${r.item.timer_code}`;
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
    async stop(id) {
      if (!this.canWrite) return;
      try {
        await CorkApi.timerStop(id);
        this.msg = "计时已结束";
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
    async release(code) {
      if (!this.canWrite) return;
      try {
        await CorkApi.gateRelease({ valve_code: code });
        this.msg = "拦截请求已原子放行";
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
    snapshot(code) {
      return this.valves.find((v) => v.valve_code === code) || null;
    },
    canRelease(code) {
      // 可放行与否完全取服务端快照，不再在前端自行判断。
      const v = this.snapshot(code);
      return !!(this.canWrite && v && v.timer_startable);
    },
    releaseHint(code) {
      const v = this.snapshot(code);
      if (!v) return "未知阀位";
      return v.timer_startable ? "可放行" : v.block_reason || "不可放行";
    },
  },
  template: `
  <div>
    <div class="panel">
      <h2>开计时</h2>
      <p style="font-size:.85rem;color:#5a6b60;margin-bottom:.6rem">
        计时主行只在阀反馈有效的同一事务内创建；断线只入拦截匣，恢复后原子放行。
      </p>
      <div class="form-row"><label>计时单号</label><input v-model="st.timer_code" :disabled="!canWrite" placeholder="TMR-..." /></div>
      <div class="form-row"><label>阀位</label>
        <select v-model="st.valve_code" :disabled="!canWrite">
          <option value="" disabled>选择阀位</option>
          <option v-for="v in valves" :key="v.valve_code" :value="v.valve_code">{{v.valve_code}} / {{v.retort_code}}</option>
        </select>
        <span v-if="st.valve_code && snapshot(st.valve_code)" :class="snapshot(st.valve_code).feedback_valid ? 'badge ok' : 'badge bad'" style="margin-left:.5rem">
          {{snapshot(st.valve_code).feedback_valid ? '反馈有效' : snapshot(st.valve_code).block_reason}}
        </span>
      </div>
      <div class="form-row"><label>蒸煮批次 id / 冲坯 id</label>
        <input type="number" v-model.number="st.steam_batch_id" :disabled="!canWrite" />
        <input type="number" v-model.number="st.blank_id" :disabled="!canWrite" style="margin-top:.3rem" />
      </div>
      <div class="form-row"><label>时长分钟</label><input type="number" v-model.number="st.minutes" :disabled="!canWrite" /></div>
      <div class="form-row"><label>口径</label>
        <label><input type="radio" value="direct" v-model="st.mode" :disabled="!canWrite" /> 甲·直接启动</label>
        <label style="margin-left:.8rem"><input type="radio" value="gate" v-model="st.mode" :disabled="!canWrite" /> 乙·拦截匣</label>
      </div>
      <button class="btn" :disabled="!canWrite" @click="start">开计时</button>
    </div>

    <div class="panel">
      <h2>拦截匣</h2>
      <p style="font-size:.85rem;color:#5a6b60;margin-bottom:.6rem">此处条目只是启动请求，尚无计时主行。</p>
      <table class="data">
        <thead><tr><th>请求</th><th>釜体</th><th>批 / 坯</th><th>分钟</th><th>时间</th><th></th></tr></thead>
        <tbody>
          <tr v-for="g in gate" :key="g.id">
            <td>{{g.ref_key}}</td><td>{{g.retort_code}}</td>
            <td>{{g.steam_batch_id}} / {{g.blank_id}}</td><td>{{g.minutes}}</td><td>{{g.at}}</td>
            <td>
              <span v-if="!canRelease(g.ref_key)" class="badge bad">{{releaseHint(g.ref_key)}}</span>
              <button class="btn ghost" :disabled="!canRelease(g.ref_key)" @click="release(g.ref_key)">放行</button>
            </td>
          </tr>
          <tr v-if="!gate.length"><td colspan="6">拦截匣空</td></tr>
        </tbody>
      </table>
    </div>

    <div class="panel">
      <h2>计时主行</h2>
      <table class="data">
        <thead><tr><th>单号</th><th>阀位</th><th>证明</th><th>批 / 坯</th><th>状态</th><th>开始</th><th></th></tr></thead>
        <tbody>
          <tr v-for="t in timers" :key="t.id">
            <td>{{t.timer_code}}</td><td>{{t.valve_code}}</td><td>{{t.proof_code}}</td>
            <td>{{t.steam_batch_id}} / {{t.blank_id}}</td>
            <td><span :class="t.status==='运行' ? 'badge ok' : 'badge'">{{t.status}}</span></td>
            <td>{{t.started_at}}</td>
            <td><button v-if="t.status==='运行'" class="btn ghost" :disabled="!canWrite" @click="stop(t.id)">结束</button></td>
          </tr>
        </tbody>
      </table>
    </div>

    <div class="panel" v-if="anomalies.length">
      <h2>假计时拆红</h2>
      <p style="font-size:.85rem;color:#a33;margin-bottom:.6rem">以下运行中计时证据链不全，禁止当作正式计时。</p>
      <table class="data">
        <thead><tr><th>单号</th><th>阀位</th><th>原因</th></tr></thead>
        <tbody><tr v-for="a in anomalies" :key="a.id"><td>{{a.timer_code}}</td><td>{{a.valve_code}}</td><td>{{a.why}}</td></tr></tbody>
      </table>
    </div>

    <p v-if="msg" style="color:#1f6b5c">{{msg}}</p>
    <p v-if="err" class="err">{{err}}</p>
  </div>
  `,
};
