const ViewRetortDesk = {
  props: ["canWrite"],
  data() {
    return { retorts: [], ledger: [], err: "", msg: "" };
  },
  async mounted() {
    await this.load();
  },
  methods: {
    async load() {
      try {
        const [r, l] = await Promise.all([CorkApi.retorts(), CorkApi.retortLedger()]);
        this.retorts = r.items || [];
        this.ledger = l.items || [];
        this.err = "";
      } catch (e) {
        this.err = e.message;
      }
    },
    isRunning(r) {
      return !!r.active_timer;
    },
  },
  template: `
  <div>
    <div class="panel">
      <h2>釜态台账</h2>
      <p style="font-size:.85rem;color:#5a6b60;margin-bottom:.6rem">按釜体归并：最新阀态、是否有正式计时在跑、拦截匣待放行数。</p>
      <table class="data">
        <thead><tr><th>釜体</th><th>阀位</th><th>最新阀态</th><th>计时</th><th>待放行</th></tr></thead>
        <tbody>
          <tr v-for="r in retorts" :key="r.retort_code">
            <td>{{r.retort_code}}</td><td>{{r.valve_code}}</td>
            <td>{{r.latest_state}} / {{r.line_ok ? '在线' : '断线'}}</td>
            <td>
              <span v-if="r.active_timer" class="badge ok">{{r.active_timer.timer_code}} 运行</span>
              <span v-else class="badge">未计时</span>
            </td>
            <td>{{r.queued_requests}}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <div class="panel">
      <h2>釜体流水</h2>
      <table class="data">
        <thead><tr><th>时间</th><th>釜体</th><th>事件</th><th>引用</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="x in ledger" :key="x.id">
            <td>{{x.at}}</td><td>{{x.retort_code}}</td>
            <td><span :class="x.state==='反馈断线' ? 'badge bad' : (x.state==='计时运行' ? 'badge ok' : 'badge')">{{x.state}}</span></td>
            <td>{{x.ref_key}}</td><td>{{x.operator}}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-if="err" class="err">{{err}}</p>
  </div>
  `,
};
