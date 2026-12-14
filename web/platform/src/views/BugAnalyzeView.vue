<template>
  <div v-show="currentTab === 'bug_analyze'" class="bug-analyze-page">
    <!-- 顶部说明条 -->
    <div class="ba-banner">
      <div class="ba-banner-left">
        <span class="ba-badge-temp">在线初诊</span>
        <span class="ba-banner-title">AI 缺陷分析工作台</span>
        <span class="ba-banner-desc">复用平台研发级诊断引擎，支持报错日志、现场截图（可直接 Ctrl+V 粘贴）及 UE 崩溃文件（CrashContext.runtime-xml / *.log）。默认不入库，确认有价值后可一键保存至缺陷治理中枢。</span>
      </div>
    </div>

    <div class="ba-grid">
      <!-- 左侧：输入区 -->
      <section class="ba-card ba-left">
        <div class="ba-card-header">
          <div class="ba-card-title">1. 问题现场与报错输入</div>
          <button type="button" class="btn btn-secondary ba-btn-xs" @click="resetForm" :disabled="analyzing || parsingCrash">
            清空表单
          </button>
        </div>

        <div class="ba-form-row ba-row-2">
          <div class="ba-field">
            <label class="ba-label">所属项目</label>
            <select v-model="form.app_name" class="ba-input">
              <option v-for="app in appList" :key="app.key" :value="app.key">
                {{ app.name || app.short_name || app.key }}
              </option>
              <option v-if="!appList.length" value="zhaiwan">默认项目</option>
            </select>
          </div>
          <div class="ba-field">
            <label class="ba-label">页面路径 / 模块（选填）</label>
            <input
              v-model="form.ui_path"
              type="text"
              class="ba-input"
              placeholder="如：生产管理 > 智能选矿 或 首页 > 实时矿山"
            />
          </div>
        </div>

        <div class="ba-field">
          <label class="ba-label">问题标题</label>
          <input
            v-model="form.title"
            type="text"
            class="ba-input"
            placeholder="简述故障现象，如：切换至智能充填页面后 UE 闪退 / 列表接口 500 报错"
          />
        </div>

        <div class="ba-field">
          <label class="ba-label">复现步骤（选填）</label>
          <textarea
            v-model="form.step"
            class="ba-textarea"
            rows="2"
            placeholder="如：1. 进入生产管理；2. 点击智能选矿；3. 连续切换 3 次后画面卡死并退出"
          ></textarea>
        </div>

        <!-- UE 崩溃文件解析区 -->
        <div class="ba-field">
          <div class="ba-label-row">
            <label class="ba-label">UE 崩溃文件自动提取（选填）</label>
            <span class="ba-hint">支持 CrashContext.runtime-xml / *.log / *.txt</span>
          </div>
          <div
            class="ba-dropzone ba-dropzone-compact"
            :class="{ dragging: isDraggingCrash }"
            @dragover.prevent="isDraggingCrash = true"
            @dragleave.prevent="isDraggingCrash = false"
            @drop.prevent="onCrashDrop"
            @click="triggerCrashFilePick"
          >
            <input
              ref="crashFileInput"
              type="file"
              accept=".xml,.runtime-xml,.log,.txt"
              style="display: none;"
              @change="onCrashFileSelected"
            />
            <div v-if="parsingCrash" class="ba-dropzone-text">正在解析崩溃文件...</div>
            <div v-else class="ba-dropzone-text">
              <span class="ba-link-accent">点击上传</span> 或拖拽 UE 崩溃文件到此处，自动提取报错与调用栈到下方日志框
            </div>
          </div>
          <div v-if="crashParseInfo" class="ba-parse-summary">
            <span class="ba-tag ba-tag-info">{{ crashParseInfo.filename }}</span>
            <span v-if="crashParseInfo.crash_type" class="ba-tag ba-tag-danger">{{ crashParseInfo.crash_type }}</span>
            <span v-if="crashParseInfo.callstack_top && crashParseInfo.callstack_top.length" class="ba-tag ba-tag-warn">
              堆栈 {{ crashParseInfo.callstack_top.length }} 帧
            </span>
            <span v-if="crashParseInfo.fatal_hits && crashParseInfo.fatal_hits.length" class="ba-tag ba-tag-warn">
              致命日志 {{ crashParseInfo.fatal_hits.length }} 条
            </span>
          </div>
        </div>

        <!-- 报错日志 / 堆栈 -->
        <div class="ba-field">
          <label class="ba-label">报错日志 / 堆栈 / 现象详情</label>
          <textarea
            v-model="form.actual_error"
            class="ba-textarea ba-mono"
            rows="6"
            placeholder="粘贴控制台报错、接口响应异常、UE Callstack 或崩溃日志片段..."
          ></textarea>
        </div>

        <!-- 现场截图上传 / 粘贴（支持最多 4 张多图对比） -->
        <div class="ba-field">
          <div class="ba-label-row">
            <label class="ba-label">
              现场截图（选填，支持多模态多图交叉对比 {{ screenshots.length }}/4）
            </label>
            <div class="ba-label-actions">
              <span class="ba-hint">支持多选上传、拖拽或连续 Ctrl+V 粘贴</span>
              <button
                v-if="screenshots.length > 0"
                type="button"
                class="btn btn-secondary ba-btn-xs"
                @click="clearAllScreenshots"
              >
                清空截图
              </button>
            </div>
          </div>

          <div v-if="screenshots.length > 0" class="ba-img-grid">
            <div v-for="(img, idx) in screenshots" :key="img.id" class="ba-img-card">
              <span class="ba-img-index">#{{ idx + 1 }}</span>
              <button
                type="button"
                class="ba-img-remove-btn"
                title="移除该截图"
                @click="removeScreenshot(idx)"
              >
                ×
              </button>
              <img :src="img.dataUrl" :alt="img.name" class="ba-img-thumb" />
              <div class="ba-img-caption" :title="img.name">{{ img.name }}</div>
            </div>
          </div>

          <div
            v-if="screenshots.length < MAX_SCREENSHOTS"
            class="ba-dropzone"
            :class="{ dragging: isDraggingImg, 'ba-dropzone-compact': screenshots.length > 0 }"
            @dragover.prevent="isDraggingImg = true"
            @dragleave.prevent="isDraggingImg = false"
            @drop.prevent="onImageDrop"
            @click="triggerImagePick"
          >
            <input
              ref="imageFileInput"
              type="file"
              accept="image/*"
              multiple
              style="display: none;"
              @change="onImageSelected"
            />
            <div class="ba-dropzone-text">
              <span class="ba-link-accent">{{ screenshots.length ? '继续添加截图' : '点击选择图片' }}</span>、拖拽图片，或直接按 <kbd class="ba-kbd">Ctrl</kbd>+<kbd class="ba-kbd">V</kbd> 粘贴（最多 {{ MAX_SCREENSHOTS }} 张）
            </div>
          </div>
        </div>

        <div class="ba-submit-bar">
          <button
            type="button"
            class="btn btn-primary ba-analyze-btn"
            :disabled="analyzing || !canAnalyze"
            @click="runAdhocAnalyze"
          >
            <span v-if="analyzing">AI 诊断研判中，请稍候...</span>
            <span v-else>开始 AI 缺陷分析</span>
          </button>
        </div>
      </section>

      <!-- 右侧：诊断结果与可选入库 -->
      <section class="ba-card ba-right">
        <div class="ba-card-header">
          <div class="ba-card-title">2. AI 诊断结论</div>
          <div v-if="result" class="ba-result-header-actions">
            <span class="ba-model-pill">{{ result.model_used }}</span>
            <button type="button" class="btn btn-secondary ba-btn-xs" @click="copyMarkdown">
              复制 Markdown
            </button>
          </div>
        </div>

        <!-- 空状态 -->
        <div v-if="!result && !analyzing" class="ba-empty-state">
          <div class="ba-empty-icon">AI</div>
          <div class="ba-empty-title">等待输入故障现场</div>
          <div class="ba-empty-desc">
            在左侧填写问题标题、报错日志，或直接 Ctrl+V 粘贴报错截图、上传 UE 崩溃文件，点击「开始 AI 缺陷分析」即可生成研发级根因定性、修复建议与指派建议。
          </div>
        </div>

        <!-- 分析中 -->
        <div v-else-if="analyzing" class="ba-loading-state">
          <div class="ba-spinner"></div>
          <div class="ba-empty-title">AI 研发专家正在分析现场凭证...</div>
          <div class="ba-empty-desc">正在结合报错堆栈、视觉截图与项目上下文定位根因，通常需要 5 ~ 15 秒。</div>
        </div>

        <!-- 诊断结果展示 -->
        <div v-else class="ba-result-body">
          <div class="ba-diag-cards">
            <div class="ba-diag-card ba-diag-category">
              <div class="ba-diag-label">问题定性</div>
              <div class="ba-diag-value">{{ result.category }}</div>
            </div>

            <div class="ba-diag-card">
              <div class="ba-diag-label">直接根因</div>
              <div class="ba-diag-value ba-pre-wrap">{{ result.root_cause }}</div>
            </div>

            <div class="ba-diag-card">
              <div class="ba-diag-label">修复建议</div>
              <div class="ba-diag-value ba-pre-wrap">{{ result.fix_action }}</div>
            </div>

            <div class="ba-diag-card ba-diag-assignee">
              <div class="ba-diag-label">建议指派</div>
              <div class="ba-diag-value">
                <span>{{ result.recommended_assignee }}</span>
                <span v-if="result.resolved_assignee && result.resolved_assignee !== result.recommended_assignee" class="ba-resolved-tag">
                  匹配责任人：{{ result.resolved_assignee }}
                </span>
              </div>
            </div>
          </div>

          <!-- 原始 Markdown 折叠预览 -->
          <details class="ba-raw-details">
            <summary>查看原始 Markdown 诊断全文</summary>
            <pre class="ba-raw-md">{{ result.analysis_notes }}</pre>
          </details>

          <!-- 可选入库区 -->
          <div class="ba-save-panel">
            <div class="ba-save-title">保存至平台缺陷库（可选）</div>
            <div class="ba-save-desc">默认不入库；如需归档追踪或推送至禅道，可补充严重度与责任人后一键保存。</div>

            <div class="ba-form-row ba-row-3">
              <div class="ba-field">
                <label class="ba-label">严重程度</label>
                <select v-model="saveForm.severity" class="ba-input">
                  <option value="High">High（严重 / 阻塞）</option>
                  <option value="Medium">Medium（一般）</option>
                  <option value="Low">Low（轻微）</option>
                </select>
              </div>
              <div class="ba-field">
                <label class="ba-label">指派责任人</label>
                <input v-model="saveForm.assignee" type="text" class="ba-input" placeholder="如：陈贻雄" />
              </div>
              <div class="ba-field">
                <label class="ba-label">补充备注（选填）</label>
                <input v-model="saveForm.remark" type="text" class="ba-input" placeholder="如：现场复现 2 次" />
              </div>
            </div>

            <div class="ba-save-actions">
              <button
                type="button"
                class="btn btn-primary"
                :disabled="saving || pushingZentao || Boolean(savedBugId)"
                @click="saveToBugHub"
              >
                <span v-if="saving">保存中...</span>
                <span v-else-if="savedBugId">已保存：{{ savedBugId }}</span>
                <span v-else>保存为正式缺陷</span>
              </button>

              <button
                v-if="!savedZentaoId"
                type="button"
                class="btn ba-btn-zentao"
                :disabled="saving || pushingZentao"
                @click="saveAndPushZentao"
              >
                <span v-if="pushingZentao">推送禅道中...</span>
                <span v-else-if="savedBugId">一键推禅道</span>
                <span v-else>一键保存并推禅道</span>
              </button>

              <a
                v-if="savedZentaoId"
                :href="savedZentaoUrl || undefined"
                target="_blank"
                rel="noopener noreferrer"
                class="ba-zentao-pill"
              >
                已推禅道 #{{ savedZentaoId }}
              </a>

              <button
                v-if="savedBugId"
                type="button"
                class="btn btn-secondary"
                @click="goToBugsHub"
              >
                前往缺陷治理中枢查看
              </button>
            </div>
          </div>
        </div>
      </section>
    </div>

    <!-- 底部：历史分析记录列表（已入库 + 本地草稿） -->
    <section class="ba-card ba-history-section">
      <div class="ba-card-header">
        <div class="ba-history-tabs">
          <span class="ba-card-title">历史分析记录</span>
          <button
            type="button"
            class="ba-tab-btn"
            :class="{ active: historyTab === 'saved' }"
            @click="historyTab = 'saved'"
          >
            已入库记录 ({{ serverHistory.length }})
          </button>
          <button
            type="button"
            class="ba-tab-btn"
            :class="{ active: historyTab === 'local' }"
            @click="historyTab = 'local'"
          >
            本地分析草稿 ({{ localHistory.length }})
          </button>
        </div>
        <div class="ba-result-header-actions">
          <button
            v-if="historyTab === 'saved'"
            type="button"
            class="btn btn-secondary ba-btn-xs"
            :disabled="loadingHistory"
            @click="fetchServerHistory"
          >
            {{ loadingHistory ? '刷新中...' : '刷新列表' }}
          </button>
          <button
            v-else-if="localHistory.length > 0"
            type="button"
            class="btn btn-secondary ba-btn-xs"
            @click="clearLocalHistory"
          >
            清空草稿
          </button>
        </div>
      </div>

      <!-- 已入库记录列表 -->
      <div v-if="historyTab === 'saved'">
        <div v-if="loadingHistory && !serverHistory.length" class="ba-history-empty">
          正在加载已入库的历史分析记录...
        </div>
        <div v-else-if="!serverHistory.length" class="ba-history-empty">
          暂无通过本工作台保存的正式缺陷记录。
        </div>
        <div v-else class="ba-history-list">
          <div v-for="item in serverHistory" :key="item.id" class="ba-history-row">
            <div class="ba-history-main">
              <div class="ba-history-top">
                <span class="ba-tag ba-tag-info">{{ item.id }}</span>
                <span class="ba-tag ba-tag-muted">{{ getAppLabel(item.app_name) }}</span>
                <span class="ba-history-title" :title="item.title">{{ item.title }}</span>
              </div>
              <div class="ba-history-meta">
                <span>路径：{{ item.ui_path || '现场手工录入' }}</span>
                <span>责任人：{{ item.assignee || 'Unassigned' }}</span>
                <span v-if="item.zentao_id" class="ba-zentao-inline">禅道 #{{ item.zentao_id }}</span>
                <span v-else class="ba-unpushed-inline">未推禅道</span>
              </div>
            </div>
            <div class="ba-history-ops">
              <button type="button" class="btn btn-secondary ba-btn-xs" @click="loadServerRecord(item)">
                载入查看
              </button>
              <button
                v-if="!item.zentao_id"
                type="button"
                class="btn ba-btn-zentao ba-btn-xs"
                :disabled="rowPushingId === item.id"
                @click="pushHistoryItemToZentao(item)"
              >
                {{ rowPushingId === item.id ? '推送中...' : '直推禅道' }}
              </button>
            </div>
          </div>
        </div>
      </div>

      <!-- 本地分析草稿列表 -->
      <div v-else>
        <div v-if="!localHistory.length" class="ba-history-empty">
          暂无本地分析草稿。每次点击「开始 AI 缺陷分析」后会自动保存在本机浏览器，方便随时回看。
        </div>
        <div v-else class="ba-history-list">
          <div v-for="(draft, idx) in localHistory" :key="draft.uid" class="ba-history-row">
            <div class="ba-history-main">
              <div class="ba-history-top">
                <span class="ba-tag ba-tag-muted">{{ getAppLabel(draft.app_name) }}</span>
                <span v-if="draft.savedBugId" class="ba-tag ba-tag-info">{{ draft.savedBugId }}</span>
                <span v-if="draft.zentaoId" class="ba-zentao-inline">禅道 #{{ draft.zentaoId }}</span>
                <span class="ba-history-title" :title="draft.title">{{ draft.title || '未命名分析' }}</span>
              </div>
              <div class="ba-history-meta">
                <span>{{ draft.createdAt }}</span>
                <span>定性：{{ draft.result && draft.result.category ? draft.result.category : '-' }}</span>
              </div>
            </div>
            <div class="ba-history-ops">
              <button type="button" class="btn btn-secondary ba-btn-xs" @click="loadLocalDraft(draft)">
                载入查看
              </button>
              <button type="button" class="btn btn-secondary ba-btn-xs" @click="deleteLocalDraft(idx)">
                删除
              </button>
            </div>
          </div>
        </div>
      </div>
    </section>
  </div>
</template>

<script>
import { inject, ref, reactive, computed, watch, onMounted, onUnmounted } from 'vue'

export default {
  name: 'BugAnalyzeView',
  setup() {
    const store = inject('platformStore')
    const { currentTab, options, showToast, fetchBugs } = store

    const MAX_SCREENSHOTS = 4
    const LOCAL_HISTORY_KEY = 'vision_platform_adhoc_history_v1'
    const MAX_LOCAL_HISTORY = 20

    const form = reactive({
      app_name: '',
      title: '',
      ui_path: '',
      step: '',
      actual_error: '',
    })

    const saveForm = reactive({
      severity: 'Medium',
      assignee: '',
      remark: '',
    })

    const screenshots = ref([])
    const crashFileInput = ref(null)
    const imageFileInput = ref(null)
    const isDraggingCrash = ref(false)
    const isDraggingImg = ref(false)
    const parsingCrash = ref(false)
    const crashParseInfo = ref(null)

    const analyzing = ref(false)
    const saving = ref(false)
    const pushingZentao = ref(false)
    const rowPushingId = ref('')
    const result = ref(null)
    const savedBugId = ref('')
    const savedZentaoId = ref('')
    const savedZentaoUrl = ref('')
    const activeDraftUid = ref('')

    const historyTab = ref('saved')
    const loadingHistory = ref(false)
    const serverHistory = ref([])
    const localHistory = ref([])

    const appList = computed(() => (options && Array.isArray(options.apps) ? options.apps : []))

    watch(
      appList,
      (apps) => {
        if (!form.app_name && apps.length > 0) {
          form.app_name = apps[0].key
        }
      },
      { immediate: true }
    )

    const canAnalyze = computed(() => {
      return Boolean(
        form.title.trim() ||
        form.step.trim() ||
        form.actual_error.trim() ||
        screenshots.value.length > 0
      )
    })

    function resetForm() {
      form.title = ''
      form.ui_path = ''
      form.step = ''
      form.actual_error = ''
      screenshots.value = []
      crashParseInfo.value = null
      result.value = null
      savedBugId.value = ''
      savedZentaoId.value = ''
      savedZentaoUrl.value = ''
      activeDraftUid.value = ''
      saveForm.severity = 'Medium'
      saveForm.assignee = ''
      saveForm.remark = ''
    }

    function getAppLabel(appKey) {
      const found = appList.value.find((a) => a.key === appKey)
      return found ? (found.short_name || found.name || appKey) : (appKey || '未知项目')
    }

    function loadLocalHistoryFromStorage() {
      try {
        const raw = localStorage.getItem(LOCAL_HISTORY_KEY)
        if (!raw) return
        const parsed = JSON.parse(raw)
        if (Array.isArray(parsed)) {
          localHistory.value = parsed.slice(0, MAX_LOCAL_HISTORY)
        }
      } catch (e) {
        localHistory.value = []
      }
    }

    function persistLocalHistory() {
      try {
        localStorage.setItem(LOCAL_HISTORY_KEY, JSON.stringify(localHistory.value.slice(0, MAX_LOCAL_HISTORY)))
      } catch (e) {}
    }

    function recordLocalDraft(diagData) {
      const uid = `draft_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`
      const now = new Date()
      const pad = (n) => String(n).padStart(2, '0')
      const createdAt = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())} ${pad(now.getHours())}:${pad(now.getMinutes())}`
      const entry = {
        uid,
        createdAt,
        app_name: form.app_name || diagData.app_name || 'zhaiwan',
        title: form.title.trim() || '现场临时排查缺陷',
        ui_path: form.ui_path.trim(),
        step: form.step.trim(),
        actual_error: form.actual_error.trim(),
        result: { ...diagData },
        severity: saveForm.severity,
        assignee: saveForm.assignee,
        remark: saveForm.remark,
        savedBugId: '',
        zentaoId: '',
        zentaoUrl: '',
      }
      localHistory.value.unshift(entry)
      if (localHistory.value.length > MAX_LOCAL_HISTORY) {
        localHistory.value = localHistory.value.slice(0, MAX_LOCAL_HISTORY)
      }
      activeDraftUid.value = uid
      persistLocalHistory()
    }

    function syncActiveDraftState(patch) {
      if (!activeDraftUid.value) return
      const target = localHistory.value.find((d) => d.uid === activeDraftUid.value)
      if (target) {
        Object.assign(target, patch)
        persistLocalHistory()
      }
    }

    async function fetchServerHistory() {
      loadingHistory.value = true
      try {
        const resp = await fetch('/api/bugs/adhoc_history?limit=30')
        if (resp.ok) {
          const data = await resp.json()
          serverHistory.value = Array.isArray(data) ? data : []
        }
      } catch (e) {
        // 静默忽略网络抖动
      } finally {
        loadingHistory.value = false
      }
    }

    function parseAnalysisNotesToResult(item) {
      const md = String(item.analysis_notes || '').trim()
      const extract = (label) => {
        const re = new RegExp(`\\*\\*【${label}】\\*\\*\\s*([\\s\\S]*?)(?=\\n\\n\\*\\*【|$)`)
        const m = md.match(re)
        return m ? m[1].trim() : ''
      }
      return {
        app_name: item.app_name || 'zhaiwan',
        model_used: '历史归档结论',
        category: extract('问题定性') || '已归档缺陷',
        root_cause: extract('直接根因') || md || '暂无记录',
        fix_action: extract('修复建议') || '请查看原始诊断全文',
        recommended_assignee: extract('建议指派') || item.assignee || 'Unassigned',
        resolved_assignee: item.assignee || 'Unassigned',
        analysis_notes: md || '暂无诊断原文',
      }
    }

    function loadServerRecord(item) {
      form.app_name = item.app_name || form.app_name
      form.title = item.title || ''
      form.ui_path = item.ui_path || ''
      form.step = item.step || ''
      form.actual_error = item.actual_error || ''
      screenshots.value = []
      crashParseInfo.value = null
      result.value = parseAnalysisNotesToResult(item)
      saveForm.severity = item.severity || 'Medium'
      saveForm.assignee = item.assignee || ''
      saveForm.remark = item.remark || ''
      savedBugId.value = item.id || ''
      savedZentaoId.value = item.zentao_id || ''
      savedZentaoUrl.value = ''
      activeDraftUid.value = ''
      showToast('已载入历史缺陷', `已回填 ${item.id} 的现场信息与诊断结论`, 'info', 2500)
    }

    function loadLocalDraft(draft) {
      form.app_name = draft.app_name || form.app_name
      form.title = draft.title || ''
      form.ui_path = draft.ui_path || ''
      form.step = draft.step || ''
      form.actual_error = draft.actual_error || ''
      screenshots.value = []
      crashParseInfo.value = null
      result.value = draft.result ? { ...draft.result } : null
      saveForm.severity = draft.severity || 'Medium'
      saveForm.assignee = draft.assignee || ''
      saveForm.remark = draft.remark || ''
      savedBugId.value = draft.savedBugId || ''
      savedZentaoId.value = draft.zentaoId || ''
      savedZentaoUrl.value = draft.zentaoUrl || ''
      activeDraftUid.value = draft.uid
      showToast('已载入本地草稿', '已恢复该次分析的文本现场与诊断结果', 'info', 2500)
    }

    function deleteLocalDraft(idx) {
      const removed = localHistory.value.splice(idx, 1)[0]
      if (removed && removed.uid === activeDraftUid.value) {
        activeDraftUid.value = ''
      }
      persistLocalHistory()
    }

    function clearLocalHistory() {
      localHistory.value = []
      activeDraftUid.value = ''
      persistLocalHistory()
    }

    function triggerCrashFilePick() {
      if (crashFileInput.value) {
        crashFileInput.value.value = ''
        crashFileInput.value.click()
      }
    }

    function onCrashFileSelected(e) {
      const file = e.target.files && e.target.files[0]
      if (file) uploadAndParseCrashFile(file)
    }

    function onCrashDrop(e) {
      isDraggingCrash.value = false
      const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0]
      if (file) uploadAndParseCrashFile(file)
    }

    async function uploadAndParseCrashFile(file) {
      parsingCrash.value = true
      try {
        const fd = new FormData()
        fd.append('file', file)
        const resp = await fetch('/api/bugs/parse_crash_file', {
          method: 'POST',
          body: fd,
        })
        const data = await resp.json()
        if (!resp.ok) {
          throw new Error(data.detail || `解析失败 (${resp.status})`)
        }
        crashParseInfo.value = data
        const summary = (data.summary_text || '').trim()
        if (summary) {
          form.actual_error = form.actual_error.trim()
            ? `${form.actual_error.trim()}\n\n${summary}`
            : summary
        }
        if (!form.title.trim()) {
          const hint = data.crash_type || data.error_message || data.filename
          if (hint) {
            form.title = `UE 崩溃排查：${String(hint).slice(0, 60)}`
          }
        }
        showToast('崩溃文件解析完成', `已从 ${data.filename} 提取核心报错信息`, 'success', 4000)
      } catch (err) {
        showToast('解析失败', err.message || String(err), 'error', 5000)
      } finally {
        parsingCrash.value = false
      }
    }

    function triggerImagePick() {
      if (imageFileInput.value) {
        imageFileInput.value.value = ''
        imageFileInput.value.click()
      }
    }

    function onImageSelected(e) {
      const files = Array.from((e.target && e.target.files) || [])
      if (files.length) addImageFiles(files)
    }

    function onImageDrop(e) {
      isDraggingImg.value = false
      const files = Array.from((e.dataTransfer && e.dataTransfer.files) || []).filter(
        (f) => f && f.type && f.type.startsWith('image/')
      )
      if (files.length) addImageFiles(files)
    }

    function addImageFiles(files) {
      const remain = MAX_SCREENSHOTS - screenshots.value.length
      if (remain <= 0) {
        showToast('截图数量已达上限', `最多支持同时分析 ${MAX_SCREENSHOTS} 张截图`, 'warning', 3500)
        return
      }
      const picked = files.slice(0, remain)
      if (files.length > remain) {
        showToast('部分图片已跳过', `最多保留 ${MAX_SCREENSHOTS} 张截图`, 'warning', 3500)
      }
      picked.forEach((file) => {
        if (file.size > 10 * 1024 * 1024) {
          showToast('图片过大', `${file.name || '截图'} 超过 10MB 已跳过`, 'warning', 4000)
          return
        }
        const reader = new FileReader()
        reader.onload = () => {
          if (screenshots.value.length >= MAX_SCREENSHOTS) return
          const dataUrl = String(reader.result || '')
          if (!dataUrl) return
          screenshots.value.push({
            id: `${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
            name: file.name || `剪贴板截图_${screenshots.value.length + 1}.png`,
            dataUrl,
          })
        }
        reader.readAsDataURL(file)
      })
    }

    function removeScreenshot(idx) {
      screenshots.value.splice(idx, 1)
    }

    function clearAllScreenshots() {
      screenshots.value = []
    }

    function handleGlobalPaste(e) {
      if (currentTab.value !== 'bug_analyze') return
      const items = e.clipboardData && e.clipboardData.items
      if (!items) return
      const imgFiles = []
      for (let i = 0; i < items.length; i++) {
        const item = items[i]
        if (item.type && item.type.startsWith('image/')) {
          const file = item.getAsFile()
          if (file) imgFiles.push(file)
        }
      }
      if (imgFiles.length > 0) {
        addImageFiles(imgFiles)
        showToast('已粘贴截图', `已添加现场截图（当前 ${Math.min(screenshots.value.length + imgFiles.length, MAX_SCREENSHOTS)}/${MAX_SCREENSHOTS}）`, 'info', 2500)
      }
    }

    onMounted(() => {
      window.addEventListener('paste', handleGlobalPaste)
      loadLocalHistoryFromStorage()
      fetchServerHistory()
    })
    onUnmounted(() => {
      window.removeEventListener('paste', handleGlobalPaste)
    })

    watch(currentTab, (tab) => {
      if (tab === 'bug_analyze') {
        fetchServerHistory()
      }
    })

    async function runAdhocAnalyze() {
      if (!canAnalyze.value || analyzing.value) return
      analyzing.value = true
      savedBugId.value = ''
      savedZentaoId.value = ''
      savedZentaoUrl.value = ''
      try {
        const imgList = screenshots.value.map((s) => s.dataUrl)
        const resp = await fetch('/api/bugs/analyze_adhoc', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            app_name: form.app_name || 'zhaiwan',
            title: form.title,
            ui_path: form.ui_path,
            step: form.step,
            actual_error: form.actual_error,
            screenshot_base64: imgList[0] || null,
            screenshots_base64: imgList,
          }),
        })
        const data = await resp.json()
        if (!resp.ok) {
          throw new Error(data.detail || `分析接口报错 (${resp.status})`)
        }
        result.value = data
        saveForm.assignee = data.resolved_assignee || data.recommended_assignee || ''
        if ((data.category || '').includes('崩溃') || (data.category || '').includes('UE')) {
          saveForm.severity = 'High'
        } else {
          saveForm.severity = 'Medium'
        }
        recordLocalDraft(data)
        showToast('AI 诊断完成', `已由 ${data.model_used} 生成根因与修复建议`, 'success', 4000)
      } catch (err) {
        showToast('AI 分析失败', err.message || String(err), 'error', 6000)
      } finally {
        analyzing.value = false
      }
    }

    async function copyMarkdown() {
      if (!result.value || !result.value.analysis_notes) return
      try {
        await navigator.clipboard.writeText(result.value.analysis_notes)
        showToast('已复制', 'Markdown 诊断内容已复制到剪贴板', 'success', 2500)
      } catch (err) {
        showToast('复制失败', '浏览器未授予剪贴板权限，请展开下方全文手动复制', 'warning', 4000)
      }
    }

    async function saveToBugHub({ silent = false } = {}) {
      if (!result.value) return null
      if (savedBugId.value) return savedBugId.value
      if (saving.value) return null
      saving.value = true
      try {
        const imgList = screenshots.value.map((s) => s.dataUrl)
        const resp = await fetch('/api/bugs/adhoc_save', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            app_name: form.app_name || result.value.app_name || 'zhaiwan',
            title: form.title.trim() || '现场临时排查缺陷',
            ui_path: form.ui_path.trim() || '现场手工录入',
            step: form.step.trim() || '人工现场复现',
            actual_error: form.actual_error.trim() || '人工现场上报',
            severity: saveForm.severity || 'Medium',
            assignee: saveForm.assignee || result.value.resolved_assignee || 'Unassigned',
            analysis_notes: result.value.analysis_notes || '',
            screenshot_base64: imgList[0] || null,
            screenshots_base64: imgList,
            remark: saveForm.remark || '',
          }),
        })
        const data = await resp.json()
        if (!resp.ok) {
          throw new Error(data.detail || `保存失败 (${resp.status})`)
        }
        savedBugId.value = data.id
        syncActiveDraftState({
          savedBugId: data.id,
          severity: saveForm.severity,
          assignee: saveForm.assignee,
          remark: saveForm.remark,
        })
        if (!silent) {
          showToast('已入库', `缺陷 ${data.id} 已保存至缺陷治理中枢`, 'success', 5000)
        }
        fetchServerHistory()
        if (typeof fetchBugs === 'function') {
          fetchBugs({ resetPage: true })
        }
        return data.id
      } catch (err) {
        showToast('保存失败', err.message || String(err), 'error', 6000)
        return null
      } finally {
        saving.value = false
      }
    }

    async function pushBugIdToZentao(bugId) {
      const resp = await fetch(`/api/bugs/${encodeURIComponent(bugId)}/sync_zentao`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      })
      const data = await resp.json()
      if (!resp.ok) {
        throw new Error(data.detail || `禅道推单失败 (${resp.status})`)
      }
      return data
    }

    async function saveAndPushZentao() {
      if (!result.value || pushingZentao.value || savedZentaoId.value) return
      let bugId = savedBugId.value
      if (!bugId) {
        bugId = await saveToBugHub({ silent: true })
        if (!bugId) return
      }
      pushingZentao.value = true
      try {
        const res = await pushBugIdToZentao(bugId)
        savedZentaoId.value = String(res.zentao_id || '')
        savedZentaoUrl.value = res.zentao_url || ''
        syncActiveDraftState({
          savedBugId: bugId,
          zentaoId: savedZentaoId.value,
          zentaoUrl: savedZentaoUrl.value,
        })
        showToast('已直推禅道', `缺陷 ${bugId} 已同步生成禅道工单 #${savedZentaoId.value}`, 'success', 6000)
        fetchServerHistory()
        if (typeof fetchBugs === 'function') {
          fetchBugs({ resetPage: true })
        }
      } catch (err) {
        showToast('禅道推单失败', err.message || String(err), 'error', 6000)
      } finally {
        pushingZentao.value = false
      }
    }

    async function pushHistoryItemToZentao(item) {
      if (!item || !item.id || rowPushingId.value) return
      rowPushingId.value = item.id
      try {
        const res = await pushBugIdToZentao(item.id)
        item.zentao_id = String(res.zentao_id || '')
        if (savedBugId.value === item.id) {
          savedZentaoId.value = item.zentao_id
          savedZentaoUrl.value = res.zentao_url || ''
        }
        showToast('已直推禅道', `缺陷 ${item.id} 已同步生成禅道工单 #${item.zentao_id}`, 'success', 5000)
        if (typeof fetchBugs === 'function') {
          fetchBugs({ resetPage: true })
        }
      } catch (err) {
        showToast('禅道推单失败', err.message || String(err), 'error', 6000)
      } finally {
        rowPushingId.value = ''
      }
    }

    function goToBugsHub() {
      currentTab.value = 'bugs'
      if (typeof fetchBugs === 'function') {
        fetchBugs({ resetPage: true })
      }
    }

    return {
      MAX_SCREENSHOTS,
      currentTab,
      appList,
      form,
      saveForm,
      screenshots,
      crashFileInput,
      imageFileInput,
      isDraggingCrash,
      isDraggingImg,
      parsingCrash,
      crashParseInfo,
      analyzing,
      saving,
      pushingZentao,
      rowPushingId,
      result,
      savedBugId,
      savedZentaoId,
      savedZentaoUrl,
      historyTab,
      loadingHistory,
      serverHistory,
      localHistory,
      canAnalyze,
      resetForm,
      getAppLabel,
      triggerCrashFilePick,
      onCrashFileSelected,
      onCrashDrop,
      triggerImagePick,
      onImageSelected,
      onImageDrop,
      removeScreenshot,
      clearAllScreenshots,
      runAdhocAnalyze,
      copyMarkdown,
      saveToBugHub,
      saveAndPushZentao,
      fetchServerHistory,
      loadServerRecord,
      loadLocalDraft,
      deleteLocalDraft,
      clearLocalHistory,
      pushHistoryItemToZentao,
      goToBugsHub,
    }
  },
}
</script>

<style scoped>
.bug-analyze-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding-bottom: 24px;
}

.ba-banner {
  background: var(--bg-card);
  border: 1px solid var(--border-color);
  border-radius: 10px;
  padding: 12px 16px;
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.ba-banner-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.ba-badge-temp {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
  background: rgba(99, 102, 241, 0.2);
  color: var(--accent-cyan);
  border: 1px solid rgba(129, 140, 248, 0.35);
}

.ba-banner-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--text-main);
}

.ba-banner-desc {
  font-size: 12px;
  color: var(--text-muted);
}

.ba-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.05fr) minmax(0, 0.95fr);
  gap: 16px;
  align-items: start;
}

@media (max-width: 1120px) {
  .ba-grid {
    grid-template-columns: 1fr;
  }
}

.ba-card {
  background: var(--bg-card);
  border: 1px solid var(--border-color);
  border-radius: 12px;
  padding: 16px 18px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.ba-card-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--border-color);
}

.ba-card-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-main);
}

.ba-form-row {
  display: grid;
  gap: 10px;
}

.ba-row-2 {
  grid-template-columns: repeat(2, minmax(0, 1fr));
}

.ba-row-3 {
  grid-template-columns: repeat(3, minmax(0, 1fr));
}

@media (max-width: 720px) {
  .ba-row-2,
  .ba-row-3 {
    grid-template-columns: 1fr;
  }
}

.ba-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.ba-label-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.ba-label {
  font-size: 12px;
  font-weight: 500;
  color: var(--text-muted);
}

.ba-hint {
  font-size: 11px;
  color: var(--text-muted);
  opacity: 0.8;
}

.ba-input,
.ba-textarea {
  width: 100%;
  background: rgba(10, 15, 28, 0.8);
  border: 1px solid var(--border-color);
  border-radius: 8px;
  color: var(--text-main);
  padding: 8px 10px;
  font-size: 13px;
  font-family: inherit;
  outline: none;
  transition: border-color 0.15s ease;
}

.ba-input:focus,
.ba-textarea:focus {
  border-color: var(--border-strong);
}

.ba-textarea {
  resize: vertical;
  line-height: 1.5;
}

.ba-mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
}

.ba-dropzone {
  border: 1px dashed rgba(129, 140, 248, 0.35);
  border-radius: 8px;
  background: rgba(15, 23, 42, 0.45);
  padding: 16px 12px;
  text-align: center;
  cursor: pointer;
  transition: border-color 0.15s ease, background 0.15s ease;
}

.ba-dropzone-compact {
  padding: 10px 12px;
}

.ba-dropzone:hover,
.ba-dropzone.dragging {
  border-color: var(--accent-cyan);
  background: rgba(99, 102, 241, 0.1);
}

.ba-dropzone-text {
  font-size: 12px;
  color: var(--text-muted);
}

.ba-link-accent {
  color: var(--accent-cyan);
  font-weight: 600;
}

.ba-kbd {
  display: inline-block;
  padding: 1px 5px;
  font-size: 11px;
  border-radius: 4px;
  background: rgba(255, 255, 255, 0.08);
  border: 1px solid rgba(255, 255, 255, 0.14);
  color: var(--text-main);
}

.ba-parse-summary {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 4px;
}

.ba-tag {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 999px;
}

.ba-tag-info {
  background: rgba(99, 102, 241, 0.16);
  color: var(--accent-cyan);
}

.ba-tag-danger {
  background: rgba(244, 63, 94, 0.18);
  color: #fda4af;
}

.ba-tag-warn {
  background: rgba(245, 158, 11, 0.18);
  color: #fcd34d;
}

.ba-label-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.ba-img-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  margin-bottom: 6px;
}

.ba-img-card {
  position: relative;
  border: 1px solid var(--border-color);
  border-radius: 8px;
  padding: 6px;
  background: rgba(10, 15, 28, 0.72);
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.ba-img-index {
  position: absolute;
  top: 8px;
  left: 8px;
  font-size: 11px;
  font-weight: 600;
  padding: 1px 6px;
  border-radius: 999px;
  background: rgba(15, 23, 42, 0.85);
  color: var(--accent-cyan);
  border: 1px solid rgba(129, 140, 248, 0.35);
}

.ba-img-remove-btn {
  position: absolute;
  top: 8px;
  right: 8px;
  width: 20px;
  height: 20px;
  border-radius: 50%;
  border: 1px solid rgba(255, 255, 255, 0.16);
  background: rgba(15, 23, 42, 0.85);
  color: #f8fafc;
  font-size: 13px;
  line-height: 1;
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
}

.ba-img-remove-btn:hover {
  background: var(--accent-danger);
  border-color: var(--accent-danger);
}

.ba-img-thumb {
  height: 116px;
  width: 100%;
  object-fit: contain;
  border-radius: 5px;
  background: #05070c;
}

.ba-img-caption {
  font-size: 11px;
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ba-submit-bar {
  display: flex;
  justify-content: flex-end;
  padding-top: 4px;
}

.ba-analyze-btn {
  min-width: 168px;
  justify-content: center;
}

.ba-btn-xs {
  padding: 4px 10px;
  font-size: 12px;
}

.ba-result-header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.ba-model-pill {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 999px;
  background: rgba(16, 185, 129, 0.14);
  color: #6ee7b7;
  border: 1px solid rgba(16, 185, 129, 0.28);
}

.ba-empty-state,
.ba-loading-state {
  min-height: 360px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  text-align: center;
  gap: 10px;
  padding: 24px;
}

.ba-empty-icon {
  width: 44px;
  height: 44px;
  border-radius: 12px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-weight: 700;
  font-size: 15px;
  color: var(--accent-cyan);
  background: rgba(99, 102, 241, 0.16);
  border: 1px solid rgba(129, 140, 248, 0.35);
}

.ba-empty-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-main);
}

.ba-empty-desc {
  font-size: 12px;
  color: var(--text-muted);
  max-width: 400px;
  line-height: 1.6;
}

.ba-spinner {
  width: 30px;
  height: 30px;
  border-radius: 50%;
  border: 3px solid rgba(129, 140, 248, 0.25);
  border-top-color: var(--accent-cyan);
  animation: ba-spin 0.85s linear infinite;
}

@keyframes ba-spin {
  to {
    transform: rotate(360deg);
  }
}

.ba-result-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.ba-diag-cards {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.ba-diag-card {
  background: rgba(15, 23, 42, 0.58);
  border: 1px solid var(--border-color);
  border-radius: 10px;
  padding: 11px 13px;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.ba-diag-category {
  border-color: rgba(129, 140, 248, 0.32);
}

.ba-diag-assignee {
  border-color: rgba(16, 185, 129, 0.28);
}

.ba-diag-label {
  font-size: 11px;
  font-weight: 600;
  color: var(--accent-cyan);
  letter-spacing: 0.3px;
}

.ba-diag-value {
  font-size: 13px;
  color: var(--text-main);
  line-height: 1.6;
}

.ba-pre-wrap {
  white-space: pre-wrap;
  word-break: break-word;
}

.ba-resolved-tag {
  display: inline-block;
  margin-left: 8px;
  font-size: 11px;
  padding: 1px 7px;
  border-radius: 999px;
  background: rgba(16, 185, 129, 0.16);
  color: #6ee7b7;
}

.ba-raw-details {
  font-size: 12px;
  color: var(--text-muted);
}

.ba-raw-details summary {
  cursor: pointer;
  user-select: none;
  padding: 4px 0;
}

.ba-raw-md {
  margin-top: 8px;
  padding: 10px 12px;
  border-radius: 8px;
  background: rgba(7, 9, 14, 0.8);
  border: 1px solid var(--border-color);
  color: #cbd5e1;
  font-size: 12px;
  white-space: pre-wrap;
  word-break: break-word;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}

.ba-save-panel {
  margin-top: 4px;
  padding-top: 12px;
  border-top: 1px dashed var(--border-color);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.ba-save-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-main);
}

.ba-save-desc {
  font-size: 12px;
  color: var(--text-muted);
}

.ba-save-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.ba-btn-zentao {
  background: rgba(16, 185, 129, 0.16);
  color: #6ee7b7;
  border: 1px solid rgba(16, 185, 129, 0.4);
}

.ba-btn-zentao:hover:not(:disabled) {
  background: rgba(16, 185, 129, 0.28);
  border-color: rgba(16, 185, 129, 0.65);
}

.ba-zentao-pill {
  display: inline-flex;
  align-items: center;
  padding: 5px 12px;
  border-radius: 8px;
  font-size: 12px;
  font-weight: 600;
  text-decoration: none;
  background: rgba(16, 185, 129, 0.16);
  color: #6ee7b7;
  border: 1px solid rgba(16, 185, 129, 0.35);
}

.ba-history-section {
  margin-top: 2px;
}

.ba-history-tabs {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.ba-tab-btn {
  padding: 4px 10px;
  font-size: 12px;
  border-radius: 6px;
  border: 1px solid var(--border-color);
  background: rgba(15, 23, 42, 0.45);
  color: var(--text-muted);
  cursor: pointer;
  transition: all 0.15s ease;
}

.ba-tab-btn.active {
  background: rgba(99, 102, 241, 0.2);
  color: var(--accent-cyan);
  border-color: rgba(129, 140, 248, 0.45);
  font-weight: 600;
}

.ba-history-empty {
  padding: 20px 12px;
  text-align: center;
  font-size: 12px;
  color: var(--text-muted);
}

.ba-history-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.ba-history-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border-radius: 8px;
  background: rgba(15, 23, 42, 0.5);
  border: 1px solid var(--border-color);
}

.ba-history-main {
  min-width: 0;
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.ba-history-top {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.ba-history-title {
  font-size: 13px;
  font-weight: 500;
  color: var(--text-main);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 560px;
}

.ba-history-meta {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  font-size: 11px;
  color: var(--text-muted);
}

.ba-tag-muted {
  background: rgba(148, 163, 184, 0.14);
  color: #cbd5e1;
}

.ba-zentao-inline {
  color: #6ee7b7;
  font-weight: 600;
}

.ba-unpushed-inline {
  color: #fbbf24;
}

.ba-history-ops {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}
</style>
