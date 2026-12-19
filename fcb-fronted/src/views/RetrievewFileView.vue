<template>
  <div
    class="relative flex min-h-screen flex-col items-center justify-center overflow-hidden p-4 font-sans transition-colors duration-700 sm:p-8"
    :class="[
      isDarkMode ? 'text-zinc-100' : 'text-zinc-900',
      hasBackground ? '' : isDarkMode ? 'bg-zinc-950' : 'bg-[#f5f5f7]'
    ]"
    :style="backgroundStyle"
  >
    <div
      v-if="hasBackground"
      class="pointer-events-none absolute inset-0"
      :class="isDarkMode ? 'bg-zinc-950/45' : 'bg-white/20'"
      aria-hidden="true"
    ></div>
    <div class="relative z-10 w-full max-w-md">
      <div
        class="relative overflow-hidden rounded-[2rem] border backdrop-blur-3xl transition-all duration-500 sm:rounded-[2.5rem]"
        :class="
          isDarkMode
            ? 'border-white/10 bg-zinc-900/75 shadow-[0_24px_80px_-32px_rgba(255,255,255,0.18)]'
            : 'border-white/70 bg-white/80 shadow-[0_24px_70px_-28px_rgba(24,24,27,0.18)]'
        "
      >
        <div
          class="absolute inset-x-0 top-0 h-px bg-gradient-to-r from-transparent via-white/20 to-transparent"
        ></div>

        <div class="px-5 pb-8 pt-8 sm:px-8 sm:pb-10 sm:pt-12">
          <PageHeader
            :title="t('retrieve.title')"
            :subtitle="t('retrieve.codeInput.placeholder')"
            mode="retrieve"
            @title-click="toSend"
          />
          <RetrieveForm
            v-model="code"
            :input-status="inputStatus"
            :error="!!error"
            @mode-change="isLongCodeMode = $event"
            @submit="handleSubmit"
          />
        </div>
        <PageFooter
          :link-text="$t('retrieve.needSendFile')"
          link-to="/send"
          :drawer-text="$t('retrieve.recordsDrawer')"
          @toggle-drawer="toggleDrawer"
        />
      </div>

      <nav
        class="mt-5 flex items-center justify-center gap-3 text-xs font-medium"
        aria-label="Utility links"
      >
        <a
          href="/collect/admin"
          class="inline-flex items-center gap-1.5 rounded-lg px-2 py-1 transition-colors"
          :class="
            isDarkMode
              ? 'text-zinc-500 hover:bg-zinc-900/60 hover:text-zinc-200'
              : 'text-slate-400 hover:bg-white/70 hover:text-zinc-800'
          "
        >
          <InboxIcon class="h-3.5 w-3.5" />
          {{ t('retrieve.collectAdmin') }}
        </a>
        <span :class="isDarkMode ? 'text-zinc-800' : 'text-slate-300'" aria-hidden="true">·</span>
        <router-link
          :to="ROUTES.ADMIN"
          class="inline-flex items-center gap-1.5 rounded-lg px-2 py-1 transition-colors"
          :class="
            isDarkMode
              ? 'text-zinc-500 hover:bg-zinc-900/60 hover:text-zinc-200'
              : 'text-slate-400 hover:bg-white/70 hover:text-zinc-800'
          "
        >
          <SettingsIcon class="h-3.5 w-3.5" />
          {{ t('retrieve.adminEntry') }}
        </router-link>
      </nav>
    </div>

    <SideDrawer :visible="showDrawer" :title="$t('retrieve.recordsDrawer')" @close="toggleDrawer">
      <FileRecordList
        :records="records"
        @view-details="viewDetails"
        @download-record="downloadRecord"
        @delete-record="deleteRecord"
      />
    </SideDrawer>

    <FileDetailModal
      :visible="!!selectedRecord"
      :record="selectedRecord"
      @close="closeDetails"
      @preview-content="showContentPreview"
      @preview-file="showFilePreview"
    />

    <ContentPreviewModal
      :visible="showPreview"
      :rendered-content="renderedContent"
      @close="closeContentPreview"
      @copy-content="copyContent"
    />

    <MediaPreviewModal
      :visible="showMediaPreview"
      :record="previewMediaRecord"
      @close="closeFilePreview"
    />
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { InboxIcon, SettingsIcon } from 'lucide-vue-next'
import { ROUTES } from '@/constants'
import PageHeader from '@/components/common/PageHeader.vue'
import RetrieveForm from '@/components/common/RetrieveForm.vue'
import PageFooter from '@/components/common/PageFooter.vue'
import SideDrawer from '@/components/common/SideDrawer.vue'
import FileDetailModal from '@/components/common/FileDetailModal.vue'
import FileRecordList from '@/components/common/FileRecordList.vue'
import ContentPreviewModal from '@/components/common/ContentPreviewModal.vue'
import MediaPreviewModal from '@/components/common/MediaPreviewModal.vue'
import { useRetrieveFlow } from '@/composables'
import { useInjectedDarkMode, useSiteBackground } from '@/composables'

const isDarkMode = useInjectedDarkMode()
const { hasBackground, backgroundStyle } = useSiteBackground()
const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const {
  code,
  inputStatus,
  error,
  records,
  selectedRecord,
  previewMediaRecord,
  showDrawer,
  showPreview,
  showMediaPreview,
  renderedContent,
  closeContentPreview,
  closeFilePreview,
  closeDetails,
  copyContent,
  deleteRecord,
  downloadRecord,
  handleSubmit,
  showContentPreview,
  showFilePreview,
  toggleDrawer,
  viewDetails
} = useRetrieveFlow()

const toSend = () => {
  router.push('/send')
}

const isLongCodeMode = ref(false)

onMounted(() => {
  const queryCode = route.query.code
  if (queryCode && typeof queryCode === 'string') {
    if (queryCode.trim().length > 5) {
      isLongCodeMode.value = true
    }
    code.value = queryCode
  }
})

watch(code, (newCode) => {
  if (!isLongCodeMode.value && newCode.length === 5) {
    void handleSubmit()
  }
})
</script>
