<template>
  <div v-show="currentTab === 'dashboard'" class="dashboard-page">
    <!-- ==================== 第一层：顶部 4 张 KPI 概览卡 ==================== -->
    <div class="grid-4" style="margin-bottom: 16px;">
      <div class="kpi-card">
        <div class="kpi-title">预设任务方案</div>
        <div class="kpi-val">{{ presetTasks.length }}</div>
        <div class="kpi-sub">当前筛选匹配 {{ filteredPresets.length }} 项</div>
      </div>

      <div class="kpi-card green" style="cursor: pointer;" @click="currentTab = 'tasks'; assetsSubTab = 'runs'" title="点击查看历史巡检任务">
        <div class="kpi-title">累计巡检批次</div>
        <div class="kpi-val">{{ globalStats.total_runs || tasks.length }}</div>
        <div class="kpi-sub">已完成 {{ globalStats.completed_runs || completedTasksCount }} 次 · 累计 {{ (globalStats.total_steps || 0).toLocaleString() }} 步</div>
      </div>

      <div class="kpi-card warning" style="cursor: pointer;" @click="runningTasksCount > 0 ? (currentTab = 'monitor') : (currentTab = 'tasks', assetsSubTab = 'queue')" title="点击查看实时监控或调度队列">
        <div class="kpi-title">运行中 / 调度计划</div>
        <div class="kpi-val">
          <span :style="{ color: runningTasksCount > 0 ? 'var(--accent-cyan)' : 'var(--text-main)' }">{{ runningTasksCount }}</span>
          <span style="font-size: 14px; color: var(--text-muted); font-weight: 500; margin-left: 6px;">/ {{ pendingQueueCount }} 排队</span>
        </div>
        <div class="kpi-sub">{{ runningTasksCount > 0 ? '任务执行中，点击进入监控大屏' : '当前无运行中任务' }}</div>
      </div>

      <div class="kpi-card danger" style="cursor: pointer;" @click="goToBugsHub({ status: '激活', resetFilters: true })" title="点击进入缺陷治理中枢（默认筛选状态=激活）">
        <div class="kpi-title">未处理激活缺陷</div>
        <div class="kpi-val" :style="{ color: totalActiveBugsCount > 0 ? 'var(--accent-danger)' : 'var(--accent-green)' }">
          {{ totalActiveBugsCount }}
        </div>
        <div class="kpi-sub">{{ totalActiveBugsCount > 0 ? '点击前往缺陷治理中枢处理' : '当前无待处理激活缺陷' }}</div>
      </div>
    </div>

    <!-- ==================== 多应用全量运行统计总览 ==================== -->
    <div v-if="appStats && appStats.length" class="app-stats-strip" aria-label="各矿山运行统计">
      <div
        v-for="item in appStats"
        :key="item.app_name"
        class="app-stat-chip"
        @click="presetAppFilter = item.app_name"
        :title="`点击筛选 ${item.display_name} 的常用方案`"
      >
        <div class="app-stat-head">
          <span class="app-stat-name">{{ item.display_name }}</span>
          <span v-if="item.active_bugs_count > 0" class="app-stat-active-badge">{{ item.active_bugs_count }} 激活</span>
        </div>
        <div class="app-stat-metrics">
          <span><strong>{{ item.runs_count }}</strong> 次运行</span>
          <span class="dot">·</span>
          <span><strong>{{ (item.total_steps || 0).toLocaleString() }}</strong> 步</span>
          <span class="dot">·</span>
          <span :style="{ color: item.bugs_count > 0 ? '#fb7185' : 'var(--text-muted)' }">
            <strong>{{ item.bugs_count }}</strong> 缺陷
          </span>
        </div>
      </div>
    </div>

    <section class="start-panel" aria-labelledby="start-panel-title">
      <div class="start-panel-copy">
        <div class="start-panel-eyebrow">开始使用</div>
        <h2 id="start-panel-title">你想什么时候检查？</h2>
        <p>现在开始一次巡检，或设置时间让系统自动运行。</p>
      </div>
      <div class="start-panel-actions">
        <button type="button" class="btn btn-primary start-action" @click="openNewTaskModal">
          <span class="start-action-title">立即巡检</span>
          <span class="start-action-hint">选择检查方式并马上开始</span>
        </button>
        <button type="button" class="btn btn-secondary start-action" @click="openCreateScheduleModal()">
          <span class="start-action-title">定时巡检</span>
          <span class="start-action-hint">安排一次或周期性自动检查</span>
        </button>
      </div>
    </section>

    <!-- 常用方案：保存过的巡检配置可直接复用 -->
    <div class="card" style="margin-bottom: 0;">
      <div class="card-header" style="flex-wrap: wrap; gap: 12px;">
        <div>
          <div class="card-title">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="var(--accent-cyan)" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2" />
            </svg>
            <span>常用巡检方案</span>
            <span class="badge badge-running" style="font-weight: 500;">共 {{ filteredPresets.length }} / {{ presetTasks.length }} 项</span>
          </div>
          <div style="font-size: 12px; color: var(--text-muted); margin-top: 4px;">
            选择已保存的方案可以直接运行，也可以调整后再开始
          </div>
        </div>

        <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap;">
          <!-- 视图切换 -->
          <div class="view-switch">
            <button
              type="button"
              class="view-switch-btn"
              :class="{ active: presetViewMode === 'card' }"
              @click="setPresetViewMode('card')"
              title="切换为卡片网格视图"
            >
              卡片视图
            </button>
            <button
              type="button"
              class="view-switch-btn"
              :class="{ active: presetViewMode === 'list' }"
              @click="setPresetViewMode('list')"
              title="切换为高密度数据列表视图"
            >
              列表视图
            </button>
          </div>

          <!-- 备用的自定义发起入口 -->
          <button
            type="button"
            class="btn btn-secondary"
            @click="openNewTaskModal"
            title="自定义本次巡检设置"
          >
            <span>自定义巡检</span>
          </button>
        </div>
      </div>

      <!-- 搜索与筛选条 -->
      <div class="filter-bar">
        <input
          v-model.trim="searchKeyword"
          type="text"
          class="form-control filter-input"
          placeholder="搜索预设任务名称..."
        />
        <select v-model="filterApp" class="form-control filter-select">
          <option value="">全部矿山应用</option>
          <option v-for="app in options.apps" :key="app.key" :value="app.key">
            {{ app.name }}
          </option>
        </select>
        <select v-model="filterMode" class="form-control filter-select">
          <option value="">全部运行模式</option>
          <option value="explore">自主探索</option>
          <option value="smoke">全量冒烟</option>
          <option value="case">用例回放</option>
        </select>
        <button
          v-if="searchKeyword || filterApp || filterMode"
          type="button"
          class="btn btn-secondary"
          @click="resetFilters"
        >
          重置
        </button>
      </div>

      <!-- 空状态 -->
      <div v-if="filteredPresets.length === 0" class="empty-box">
        <div style="font-size: 28px; margin-bottom: 10px;">📭</div>
        <div v-if="presetTasks.length === 0">还没有保存的常用方案。你可以先点上方“立即巡检”开始，之后再把配置保存下来重复使用。</div>
        <div v-else>没有符合当前筛选条件的预设任务，请尝试调整搜索词或筛选条件。</div>
      </div>

      <!-- 1. 卡片网格视图 -->
      <div v-else-if="presetViewMode === 'card'" class="grid-3" style="margin-top: 14px;">
        <div v-for="p in filteredPresets" :key="p.id" class="preset-card">
          <div>
            <div class="preset-card-top">
              <span
                class="badge"
                :class="(p.tour || p.mode === 'smoke') ? 'badge-running' : (p.mode === 'case' ? 'badge-low' : 'badge-high')"
              >
                {{ getPresetModeLabel(p) }}
              </span>
              <button
                type="button"
                class="icon-del-btn"
                @click="deletePreset(p)"
                title="彻底删除此预设"
              >
                删除
              </button>
            </div>

            <div class="preset-app-tag">
              <span style="color: var(--accent-cyan);">●</span>
              <span>{{ getAppName(p.app_name) }}</span>
            </div>

            <div class="preset-title">{{ p.title }}</div>

            <div class="preset-meta">
              <span>步数：<b style="color: var(--text-main);">{{ p.max_steps ? p.max_steps + ' 步' : '无限制' }}</b></span>
              <span class="meta-sep">·</span>
              <span>时限：<b style="color: var(--accent-warning);">{{ p.max_times }} 分钟</b></span>
            </div>
          </div>

          <div class="preset-card-actions">
            <button
              type="button"
              class="btn btn-secondary btn-xs"
              style="flex: 1;"
              @click="openPresetDetail(p)"
              title="查看完整提示词与高阶参数"
            >
              详情
            </button>
            <button
              type="button"
              class="btn btn-secondary btn-xs"
              style="flex: 1;"
              @click="loadPresetToForm(p)"
              title="弹窗编辑配置，可微调并直接覆盖或另存"
            >
              编辑
            </button>
            <button
              type="button"
              class="btn btn-primary btn-xs"
              style="flex: 1.2;"
              @click="launchPreset(p)"
              title="立即以当前预设创建并启动巡检任务"
            >
              立即运行
            </button>
          </div>
        </div>
      </div>

      <!-- 2. 数据列表视图 -->
      <div v-else class="table-responsive" style="margin-top: 14px;">
        <table class="data-table">
          <thead>
            <tr>
              <th style="text-align: center; width: 56px;">序号</th>
              <th style="cursor: pointer; user-select: none; min-width: 200px;" @click="togglePresetSort('title')" title="点击按任务名称排序">
                <div style="display: inline-flex; align-items: center;">
                  <span>任务名称</span>
                  <span class="sort-arrows">
                    <svg viewBox="0 0 10 5" width="8" height="4"><polygon points="5,0 10,5 0,5" :fill="presetSortField === 'title' && presetSortOrder === 'asc' ? 'var(--accent-cyan)' : '#475569'" /></svg>
                    <svg viewBox="0 0 10 5" width="8" height="4"><polygon points="0,0 10,0 5,5" :fill="presetSortField === 'title' && presetSortOrder === 'desc' ? 'var(--accent-cyan)' : '#475569'" /></svg>
                  </span>
                </div>
              </th>
              <th style="cursor: pointer; user-select: none; min-width: 130px;" @click="togglePresetSort('app_name')" title="点击按运行矿山排序">
                <div style="display: inline-flex; align-items: center;">
                  <span>运行矿山</span>
                  <span class="sort-arrows">
                    <svg viewBox="0 0 10 5" width="8" height="4"><polygon points="5,0 10,5 0,5" :fill="presetSortField === 'app_name' && presetSortOrder === 'asc' ? 'var(--accent-cyan)' : '#475569'" /></svg>
                    <svg viewBox="0 0 10 5" width="8" height="4"><polygon points="0,0 10,0 5,5" :fill="presetSortField === 'app_name' && presetSortOrder === 'desc' ? 'var(--accent-cyan)' : '#475569'" /></svg>
                  </span>
                </div>
              </th>
              <th style="cursor: pointer; user-select: none; min-width: 110px;" @click="togglePresetSort('mode')" title="点击按运行模式排序">
                <div style="display: inline-flex; align-items: center;">
                  <span>运行模式</span>
                  <span class="sort-arrows">
                    <svg viewBox="0 0 10 5" width="8" height="4"><polygon points="5,0 10,5 0,5" :fill="presetSortField === 'mode' && presetSortOrder === 'asc' ? 'var(--accent-cyan)' : '#475569'" /></svg>
                    <svg viewBox="0 0 10 5" width="8" height="4"><polygon points="0,0 10,0 5,5" :fill="presetSortField === 'mode' && presetSortOrder === 'desc' ? 'var(--accent-cyan)' : '#475569'" /></svg>
                  </span>
                </div>
              </th>
              <th style="cursor: pointer; user-select: none; min-width: 130px;" @click="togglePresetSort('max_steps')" title="点击按最大步数限制排序">
                <div style="display: inline-flex; align-items: center;">
                  <span>最大步数</span>
                  <span class="sort-arrows">
                    <svg viewBox="0 0 10 5" width="8" height="4"><polygon points="5,0 10,5 0,5" :fill="presetSortField === 'max_steps' && presetSortOrder === 'asc' ? 'var(--accent-cyan)' : '#475569'" /></svg>
                    <svg viewBox="0 0 10 5" width="8" height="4"><polygon points="0,0 10,0 5,5" :fill="presetSortField === 'max_steps' && presetSortOrder === 'desc' ? 'var(--accent-cyan)' : '#475569'" /></svg>
                  </span>
                </div>
              </th>
              <th style="cursor: pointer; user-select: none; min-width: 120px;" @click="togglePresetSort('max_times')" title="点击按最长运行时间排序">
                <div style="display: inline-flex; align-items: center;">
                  <span>超时时限</span>
                  <span class="sort-arrows">
                    <svg viewBox="0 0 10 5" width="8" height="4"><polygon points="5,0 10,5 0,5" :fill="presetSortField === 'max_times' && presetSortOrder === 'asc' ? 'var(--accent-cyan)' : '#475569'" /></svg>
                    <svg viewBox="0 0 10 5" width="8" height="4"><polygon points="0,0 10,0 5,5" :fill="presetSortField === 'max_times' && presetSortOrder === 'desc' ? 'var(--accent-cyan)' : '#475569'" /></svg>
                  </span>
                </div>
              </th>
              <th style="min-width: 260px;">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(p, index) in filteredPresets" :key="p.id">
              <td style="text-align: center; color: var(--text-muted); font-family: monospace;">
                {{ index + 1 }}
              </td>
              <td>
                <span style="font-weight: 600; color: var(--text-main);">{{ p.title }}</span>
              </td>
              <td>
                <span style="color: var(--accent-cyan); font-weight: 500; font-size: 12px;">
                  {{ getAppName(p.app_name) }}
                </span>
              </td>
              <td>
                <span
                  class="badge"
                  :class="(p.tour || p.mode === 'smoke') ? 'badge-running' : (p.mode === 'case' ? 'badge-low' : 'badge-high')"
                >
                  {{ getPresetModeLabel(p) }}
                </span>
              </td>
              <td>
                <span style="font-family: monospace;" :style="{ color: p.max_steps ? 'var(--text-main)' : 'var(--text-muted)' }">
                  {{ p.max_steps ? (p.max_steps + ' 步') : '无限制' }}
                </span>
              </td>
              <td>
                <span style="font-family: monospace; color: var(--accent-warning);">
                  {{ p.max_times }} 分钟
                </span>
              </td>
              <td style="white-space: nowrap;">
                <div style="display: inline-flex; align-items: center; gap: 6px;">
                  <button type="button" class="btn btn-secondary btn-xs" @click="openPresetDetail(p)" title="查看完整提示词与详细参数">详情</button>
                  <button type="button" class="btn btn-secondary btn-xs" @click="loadPresetToForm(p)" title="弹窗编辑配置">编辑</button>
                  <button type="button" class="btn btn-primary btn-xs" @click="launchPreset(p)" title="立即启动巡检">立即运行</button>
                  <button type="button" class="btn btn-danger btn-xs" @click="deletePreset(p)" title="删除此预设">删除</button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>

<script>
import { inject, ref, computed } from 'vue'

export default {
  name: 'DashboardView',
  setup() {
    const store = inject('platformStore')

    const searchKeyword = ref('')
    const filterApp = ref('')
    const filterMode = ref('')

    function resetFilters() {
      searchKeyword.value = ''
      filterApp.value = ''
      filterMode.value = ''
    }

    const filteredPresets = computed(() => {
      const list = store.sortedPresetTasks.value || []
      const kw = searchKeyword.value.toLowerCase()
      return list.filter((p) => {
        if (filterApp.value && p.app_name !== filterApp.value) return false
        if (filterMode.value) {
          const isSmoke = Boolean(p.tour || p.mode === 'smoke')
          const normalized = isSmoke ? 'smoke' : (p.mode || 'explore')
          if (normalized !== filterMode.value) return false
        }
        if (kw) {
          const title = String(p.title || '').toLowerCase()
          const appLabel = String(store.getAppName(p.app_name) || '').toLowerCase()
          if (!title.includes(kw) && !appLabel.includes(kw)) return false
        }
        return true
      })
    })

    const runningTasksCount = computed(() =>
      (store.tasks.value || []).filter((t) => t.status === 'running').length
    )

    const completedTasksCount = computed(() =>
      (store.tasks.value || []).filter((t) => t.status === 'completed').length
    )

    const totalActiveBugsCount = computed(() =>
      (store.tasks.value || []).reduce((acc, t) => acc + (Number(t.active_bugs_count) || 0), 0)
    )

    return {
      ...store,
      searchKeyword,
      filterApp,
      filterMode,
      resetFilters,
      filteredPresets,
      runningTasksCount,
      completedTasksCount,
      totalActiveBugsCount,
    }
  },
}
</script>

<style scoped>
.view-switch {
  display: inline-flex;
  background: var(--bg-elevated);
  border: 1px solid var(--border-color);
  border-radius: 6px;
  padding: 2px;
}

.app-stats-strip {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 12px;
  margin-bottom: 16px;
}

.app-stat-chip {
  background: rgba(15, 23, 42, 0.72);
  border: 1px solid rgba(255, 255, 255, 0.08);
  border-radius: 10px;
  padding: 12px 14px;
  cursor: pointer;
  transition: all 0.2s ease;
}

.app-stat-chip:hover {
  background: rgba(30, 41, 59, 0.85);
  border-color: rgba(56, 189, 248, 0.35);
  transform: translateY(-1px);
}

.app-stat-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 6px;
}

.app-stat-name {
  font-size: 13px;
  font-weight: 700;
  color: var(--text-main);
}

.app-stat-active-badge {
  font-size: 11px;
  font-weight: 600;
  padding: 1px 7px;
  border-radius: 999px;
  background: rgba(244, 63, 94, 0.16);
  color: #fb7185;
  border: 1px solid rgba(244, 63, 94, 0.3);
}

.app-stat-metrics {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 12px;
  color: var(--text-muted);
}

.app-stat-metrics strong {
  color: var(--text-main);
  font-weight: 600;
}

.app-stat-metrics .dot {
  opacity: 0.45;
}

.start-panel {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 24px;
  margin-bottom: 16px;
  padding: 22px 24px;
  border: 1px solid rgba(56, 189, 248, 0.3);
  border-radius: 12px;
  background: linear-gradient(115deg, rgba(14, 33, 52, 0.98), rgba(15, 23, 42, 0.92));
}

.start-panel-eyebrow {
  color: var(--accent-cyan);
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}

.start-panel-copy h2 {
  margin: 5px 0 4px;
  color: var(--text-main);
  font-size: 19px;
}

.start-panel-copy p {
  margin: 0;
  color: var(--text-muted);
  font-size: 13px;
}

.start-panel-actions {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-shrink: 0;
}

.start-action {
  display: flex !important;
  flex-direction: column !important;
  align-items: flex-start !important;
  justify-content: center !important;
  height: auto !important;
  min-height: 58px;
  min-width: 200px;
  padding: 12px 20px !important;
  border-radius: 12px !important;
  text-align: left;
  line-height: normal;
  transition: all 0.22s cubic-bezier(0.16, 1, 0.3, 1);
  box-sizing: border-box;
}

.start-action.btn-primary {
  background: linear-gradient(135deg, #6366f1 0%, #4f46e5 100%) !important;
  border: 1px solid rgba(165, 180, 252, 0.35) !important;
  box-shadow: 0 4px 16px rgba(99, 102, 241, 0.32) !important;
  color: #ffffff !important;
}

.start-action.btn-primary:hover {
  background: linear-gradient(135deg, #7175f7 0%, #5b53ea 100%) !important;
  border-color: rgba(199, 210, 254, 0.6) !important;
  box-shadow: 0 6px 22px rgba(99, 102, 241, 0.48) !important;
  transform: translateY(-2px);
}

.start-action.btn-secondary {
  background: rgba(15, 23, 42, 0.75) !important;
  border: 1px solid rgba(255, 255, 255, 0.12) !important;
  color: var(--text-main, #f8fafc) !important;
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.2) !important;
}

.start-action.btn-secondary:hover {
  background: rgba(30, 41, 59, 0.9) !important;
  border-color: rgba(148, 163, 184, 0.35) !important;
  box-shadow: 0 6px 18px rgba(0, 0, 0, 0.35) !important;
  transform: translateY(-2px);
}

.start-action:active {
  transform: translateY(0) !important;
}

.start-action-title {
  font-size: 14.5px;
  font-weight: 600;
  letter-spacing: 0.02em;
  line-height: 1.3;
}

.start-action-hint {
  font-size: 11.5px;
  line-height: 1.35;
  margin-top: 3px;
  font-weight: 400;
}

.start-action.btn-primary .start-action-hint {
  color: rgba(238, 242, 255, 0.88);
}

.start-action.btn-secondary .start-action-hint {
  color: var(--text-muted, #94a3b8);
}

@media (max-width: 760px) {
  .start-panel {
    align-items: stretch;
    flex-direction: column;
  }

  .start-panel-actions {
    flex-direction: column;
  }

  .start-action {
    width: 100%;
  }
}

.view-switch-btn {
  padding: 4px 12px;
  font-size: 12px;
  border-radius: 4px;
  border: none;
  background: transparent;
  color: var(--text-muted);
  cursor: pointer;
  transition: all 0.15s ease;
}

.view-switch-btn.active {
  background: linear-gradient(135deg, #6366f1, #4f46e5);
  color: #ffffff;
  font-weight: 600;
  box-shadow: 0 2px 8px rgba(99, 102, 241, 0.35);
}

.filter-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--border-color);
}

.filter-input {
  max-width: 260px;
  height: 32px;
  padding: 0 12px;
}

.filter-select {
  width: auto;
  min-width: 140px;
  height: 32px;
  padding: 0 10px;
}

.empty-box {
  padding: 40px 24px;
  text-align: center;
  color: var(--text-muted);
  font-size: 13px;
}

.preset-card {
  background: var(--bg-elevated);
  border: 1px solid var(--border-color);
  border-radius: 14px;
  padding: 16px 18px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  transition: transform 0.2s ease, border-color 0.2s ease, box-shadow 0.2s ease;
}

.preset-card:hover {
  transform: translateY(-2px);
  border-color: var(--border-strong);
  box-shadow: 0 10px 24px rgba(0, 0, 0, 0.4);
}

.preset-card-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
}

.icon-del-btn {
  background: transparent;
  border: 1px solid rgba(240, 82, 82, 0.25);
  border-radius: 4px;
  color: #ff6b6b;
  cursor: pointer;
  padding: 2px 8px;
  font-size: 11px;
  transition: all 0.15s ease;
}

.icon-del-btn:hover {
  background: rgba(240, 82, 82, 0.16);
  border-color: var(--accent-danger);
}

.preset-app-tag {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--text-muted);
  margin-bottom: 6px;
}

.preset-title {
  font-weight: 600;
  font-size: 14px;
  color: var(--text-main);
  margin-bottom: 10px;
  line-height: 1.4;
}

.preset-meta {
  font-size: 12px;
  color: var(--text-muted);
  margin-bottom: 14px;
}

.meta-sep {
  margin: 0 6px;
}

.preset-card-actions {
  display: flex;
  gap: 8px;
  margin-top: auto;
  border-top: 1px solid var(--border-color);
  padding-top: 12px;
  align-items: center;
}

.btn-xs {
  height: 28px;
  padding: 0 10px;
  font-size: 12px;
}

.sort-arrows {
  display: inline-flex;
  flex-direction: column;
  align-items: center;
  vertical-align: middle;
  margin-left: 6px;
  gap: 2px;
}
</style>
