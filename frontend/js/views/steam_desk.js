const ViewSteamDesk = {
  props: ["canWrite"],
  data() {
    return {
      steam: [],
      err: "",
      msg: "",
      st: { batch_code: "", blank_id: null, pick_id: null, minutes: 45, temp_c: 102 },
      timers: [],
      valves: [],
    };
  },
  async mounted() {
    await this.load();
  },
  methods: {
    async load() {
      try {
        const [st, tm, vl] = await Promise.all([
          CorkApi.json("/api/steam/batches"),
          CorkApi.timers(),
          CorkApi.valves(),
        ]);
        this.steam = st.items || [];
        this.timers = tm.items || [];
        this.valves = vl.items || [];
        this.err = "";
      } catch (e) {
        this.err = e.message;
      }
    },
    timerFor(batchId) {
      return this.timers.find((t) => t.steam_batch_id === batchId && t.status === "运行") || null;
    },
    blockedValves() {
      // 断线阀只做提示，不把页面刷成可开。
      return this.valves.filter((v) => !v.feedback_valid).map((v) => `${v.valve_code}:${v.block_reason}`);
    },
    async openSteam() {
      if (!this.canWrite) return;
      try {
        await CorkApi.steamOpen(this.st);
        this.msg = "蒸煮消毒已开";
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
    async closeSteam(id) {
      if (!this.canWrite) return;
      try {
        await CorkApi.steamClose(id);
        this.msg = "消毒已结批";
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
  },
  template: `
  <div>
    <div class="panel">
      <h2>蒸煮消毒</h2>
      <p style="font-size:.85rem;color:#5a6b60;margin-bottom:.6rem">正式检选通过后开消毒；结批后方可入垛出库。开正式计时请到「蒸煮计时」页，断线阀不在此处变可开。</p>
      <p v-if="blockedValves().length" class="err">阀反馈断线：{{blockedValves().join('；')}}</p>
      <div class="form-row"><label>批次号</label><input v-model="st.batch_code" :disabled="!canWrite" /></div>
      <div class="form-row"><label>冲坯 id</label><input type="number" v-model.number="st.blank_id" :disabled="!canWrite" /></div>
      <div class="form-row"><label>检选 id</label><input type="number" v-model.number="st.pick_id" :disabled="!canWrite" /></div>
      <div class="form-row"><label>时长分钟</label><input type="number" v-model.number="st.minutes" :disabled="!canWrite" /></div>
      <div class="form-row"><label>槽温 ℃</label><input type="number" v-model.number="st.temp_c" :disabled="!canWrite" /></div>
      <button class="btn" :disabled="!canWrite" @click="openSteam">开消毒</button>
    </div>
    <div class="panel">
      <h2>消毒批次</h2>
      <table class="data">
        <thead><tr><th>批次</th><th>分钟</th><th>温度</th><th>正式计时</th><th>结批</th><th></th></tr></thead>
        <tbody>
          <tr v-for="s in steam" :key="s.id">
            <td>{{s.batch_code}}</td><td>{{s.minutes}}</td><td>{{s.temp_c}}</td>
            <td>
              <span v-if="timerFor(s.id)" class="badge ok">{{timerFor(s.id).timer_code}}</span>
              <span v-else class="badge">无正式计时</span>
            </td>
            <td>{{s.closed ? '是' : '否'}}</td>
            <td>
              <button v-if="!s.closed" class="btn ghost" :disabled="!canWrite" @click="closeSteam(s.id)">结批</button>
              <span v-else class="badge">已结</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-if="msg" style="color:#1f6b5c">{{msg}}</p>
    <p v-if="err" class="err">{{err}}</p>
  </div>
  `,
};
