const ViewValveDesk = {
  props: ["canWrite"],
  data() {
    return {
      valves: [],
      err: "",
      msg: "",
      fb: { valve_code: "", state: "开启", line_ok: true, note: "" },
    };
  },
  async mounted() {
    await this.load();
  },
  methods: {
    async load() {
      try {
        const r = await CorkApi.valves();
        this.valves = r.items || [];
        this.err = "";
      } catch (e) {
        this.err = e.message;
      }
    },
    pick(v) {
      this.fb.valve_code = v.valve_code;
    },
    async report() {
      if (!this.canWrite) return;
      try {
        await CorkApi.valveFeedback(this.fb.valve_code, {
          state: this.fb.state,
          line_ok: this.fb.line_ok,
          note: this.fb.note,
        });
        this.msg = "阀位反馈已落库（仅作读数，不启动计时）";
        await this.load();
      } catch (e) {
        this.err = e.message;
      }
    },
    stateClass(v) {
      return v.feedback_valid ? "badge ok" : "badge bad";
    },
  },
  template: `
  <div>
    <div class="panel">
      <h2>阀位巡检</h2>
      <p style="font-size:.85rem;color:#5a6b60;margin-bottom:.6rem">
        反馈有效仅指「通讯在线 + 阀位开启 + 读数未过期」。此处只录读数，开计时请去计时页。
      </p>
      <table class="data">
        <thead><tr><th>阀位</th><th>釜体</th><th>最新反馈</th><th>线况</th><th>时效(s)</th><th>可开计时</th><th></th></tr></thead>
        <tbody>
          <tr v-for="v in valves" :key="v.valve_code">
            <td>{{v.valve_code}}</td>
            <td>{{v.retort_code}}</td>
            <td>{{v.latest_feedback ? v.latest_feedback.state : '无反馈'}}</td>
            <td>{{v.latest_feedback && v.latest_feedback.line_ok ? '在线' : '断线'}}</td>
            <td>{{v.feedback_age_sec == null ? '—' : Math.round(v.feedback_age_sec)}}</td>
            <td><span :class="stateClass(v)">{{v.timer_startable ? '可开' : v.block_reason}}</span></td>
            <td><button class="btn ghost" :disabled="!canWrite" @click="pick(v)">选此阀</button></td>
          </tr>
        </tbody>
      </table>
    </div>
    <div class="panel">
      <h2>录入阀反馈</h2>
      <div class="form-row"><label>阀位编号</label><input v-model="fb.valve_code" :disabled="!canWrite" placeholder="VLV-01" /></div>
      <div class="form-row"><label>阀位状态</label>
        <select v-model="fb.state" :disabled="!canWrite">
          <option>开启</option><option>关闭</option><option>断线</option><option>故障</option><option>未知</option>
        </select>
      </div>
      <div class="form-row"><label>通讯线</label>
        <label><input type="radio" :value="true" v-model="fb.line_ok" :disabled="!canWrite" /> 在线</label>
        <label style="margin-left:.8rem"><input type="radio" :value="false" v-model="fb.line_ok" :disabled="!canWrite" /> 断线</label>
      </div>
      <div class="form-row"><label>备注</label><input v-model="fb.note" :disabled="!canWrite" /></div>
      <button class="btn" :disabled="!canWrite" @click="report">报反馈读数</button>
    </div>
    <p v-if="msg" style="color:#1f6b5c">{{msg}}</p>
    <p v-if="err" class="err">{{err}}</p>
  </div>
  `,
};
