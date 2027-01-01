export type StyleInfo = {
  style_id: string;
  name: string;
  description: string;
  credits?: number;
};

export type TemplateInfo = {
  template_id: string;
  name: string;
  scenario: string;
  style_id: string;
  mode_id: string;
  tags: string[];
  script_starter: string;
  input_hint: string;
};

export type SkillInfo = {
  skill_id: string;
  name: string;
  scenario: string;
  recommended_style_id: string;
  recommended_mode_id: string;
  input_hint: string;
};

export type ModeInfo = {
  mode_id: string;
  name: string;
  description: string;
  billing_unit: string;
  credit_rate: number;
  implementation_status: string;
  status_note: string;
  accepts_portrait: boolean;
  accepts_scene_media: boolean;
};

export type VoiceInfo = {
  voice_id: string;
  name: string;
  language: string;
  provider: string;
};

export type PackageInfo = {
  package_id: string;
  name: string;
  credits: number;
  amount_cents: number;
};

export type SystemStatus = {
  moderation_professional: boolean;
  moderation_warning: string | null;
  tts_provider: string;
  ai_disclosure_text: string;
  ai_provider_code: string;
  max_concurrent_renders: number;
  max_queued_tasks: number;
};

export type BootstrapData = {
  styles: StyleInfo[];
  templates: TemplateInfo[];
  skills: SkillInfo[];
  modes: ModeInfo[];
  voices: VoiceInfo[];
  system: SystemStatus;
  user?: { email: string; credits: number };
  usage?: { total_generations: number; today_generations: number };
  packages?: PackageInfo[];
};

export type TaskView = {
  task_id: string;
  text: string;
  style_id: string;
  mode_id?: string | null;
  template_id?: string | null;
  status: "pending" | "running" | "done" | "failed" | null;
  error?: string | null;
  video_url?: string | null;
  created_at?: number;
  is_real_tts?: boolean | null;
  tts_provider?: string | null;
  qc?: {
    pass: boolean;
    issues: string[];
    duration_sec: number;
    resolution: string;
    subtitle_alignment?: string;
    tts?: { provider?: string | null; is_real?: boolean; error?: string | null; attempts?: string[] } | null;
    asr?: { enabled?: boolean; notes?: string[]; warnings?: string[] } | null;
  } | null;
  ai_disclosure?: boolean;
  batch?: boolean;
  /** 成片已按保留期清理（后端 expire_media.py；记录还在，文件没了） */
  media_expired?: boolean;
  /** 动态定价账单：预扣/实扣/退补（后端 pricing.settle_task 写入，见 backend/app/pricing.py） */
  billing?: {
    charged?: number;
    credits?: number;
    refunded?: number;
    surcharged?: number;
    cost_yuan?: number;
    price_yuan?: number;
    note?: string;
  } | null;
};

export type AppliedPreset = {
  label: string;
  text: string;
  styleId?: string;
  templateId?: string;
  modeId?: string;
};

export type ScriptBatchResult = {
  scripts: string[];
  source: "template_combo" | "llm_expand";
  ai_generated: boolean;
  count: number;
  notice: string;
  /** 对话规则命中的提示：超长截断/补 CTA/表述规范词，需人工确认 */
  rule_issues?: string[];
};

export type ScriptImportResult = {
  texts: string[];
  skipped: { line: number; reason: string; preview: string }[];
  total: number;
  unique: number;
};

export type QueueStatus = {
  active: number;
  max_queued: number;
  max_concurrent: number;
  batch_texts_limit: number;
};
