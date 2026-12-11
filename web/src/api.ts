export type Niche = {
  id: string;
  label: string;
  blurb: string;
  ideal_s: [number, number];
  preset: string;
  zoom: number;
  hook_playbook: string;
  avoid: string;
  caption_voice: string;
  hashtags: string[];
};

export type Config = {
  presets: string[];
  rights: string[];
  has_llm_key: boolean;
  picker_default: "llm" | "local" | "heuristic";
  niches: Niche[];
  local_llm: { ready: boolean; model: string; detail: string };
  queue: string;
  problems: string[];
  layouts: string[];
  gameplay: { id: string; title: string; duration_s: number }[];
  post_platforms: string[];
  defaults: { count: number; min_s: number; max_s: number };
};

export type Job = {
  id: string;
  kind: "process" | "rerender" | "variants";
  status: "queued" | "running" | "done" | "failed";
  stage: string | null;
  label: string;
  source_id: string | null;
  clip_id: string | null;
  error: string | null;
  economics?: { llm_cost_usd: number; processing_seconds: number; clips: number };
};

export type Clip = {
  source_id: string;
  clip_id: string;
  status: "pending_review" | "approved" | "rejected";
  version: string;
  rank: number;
  score: number;
  title: string;
  hook_line: string;
  reason: string;
  scorer: "llm" | "heuristic";
  breakdown: Record<string, number>;
  start: number;
  end: number;
  duration: number;
  preset: string;
  credit: string;
  source_title: string;
  has_video: boolean;
  hook_variants: string[];
  layout: string;
  requested_layout: string;
  tightened_s: number;
  tighten: boolean;
  render_notes: string[];
  output_duration: number | null;
  has_post_text: boolean;
  campaign: { title: string; url: string | null; joined: boolean } | null;
  blocking: string[];
  variants: { n: number; hook: string; file: string }[];
  posts: { count: number; views: number; payout_usd: number };
  quality: number;
  keywords: string[];
  niche: string | null;
  zooms: number;
  originality: number;
  platforms_posted: string[];
  llm_score: number;
  signal_score: number;
  vault: { state: VaultState; error: string | null } | null; // null = no vault connected
};

export type PlatformPost = {
  platform: string;
  title: string;
  caption: string;
  hashtags: string[];
  mentions: string[];
  disclosure: string | null;
  credit: string | null;
  text: string;
  alternatives: string[];
};

export type CampaignBrief = {
  marketplace: string | null;
  id: string | null;
  url: string | null;
  title: string;
  brand: string | null;
  description: string;
  platforms: string[];
  required_hashtags: string[];
  disclosure_hashtags: string[];
  required_mentions: string[];
  min_length_s: number | null;
  max_length_s: number | null;
  focus: string;
  origin: "scout" | "manual";
};

export type Check = { id: string; ok: boolean; level: "block" | "warn" | "info"; message: string };

export type PostText = {
  kit: null | {
    posts: Record<string, PlatformPost>;
    topic_tags: string[];
    broad_tag: string | null;
    generated_by: "llm" | "template" | "edited";
  };
  checks: Check[];
  campaign: CampaignBrief | null;
};

export type Post = {
  id: string;
  source_id: string;
  clip_id: string;
  platform: string;
  url: string;
  account: string;
  variant: string;
  campaign_url: string | null;
  posted_at: string;
  views: number | null;
  views_checked_at: string | null;
  payout_usd: number | null;
  note: string;
  clip_title?: string;
  likes: number | null;
  comments: number | null;
  shares: number | null;
  saves: number | null;
  avg_watch_s: number | null;
  completion_pct: number | null;
  caption_variant: "" | "alt";
  hashtags: string[];
};

type Bucket = { posts: number; views: number; payout_usd: number; views_per_post: number | null; usd_per_1k_views: number | null };

export type Earnings = {
  total: Bucket;
  by_month: (Bucket & { month: string })[];
  by_platform: (Bucket & { platform: string })[];
  by_campaign: (Bucket & { campaign_url: string | null; title: string | null })[];
  posts: Post[];
  view_factor: {
    measured: { factor: number | null; raw?: number; posts: number; campaigns?: number; needed?: number } | null;
    setting: number;
    auto: boolean;
    used_by_last_scout: number | null;
    source_of_last_scout: string | null;
  };
};

export type Hashtags = { pools: Record<string, string[]>; updated_at: string | null; note: string; starter: boolean };

export type ScoutCampaign = {
  rank: number;
  is_new: boolean;
  marketplace: string;
  id: string;
  url: string;
  title: string;
  brand: string | null;
  category: string | null;
  platforms: string[];
  cpm: number;
  cpm_min: number | null;
  threshold_views: number;
  max_payout: number | null;
  budget_remaining: number | null;
  budget_total: number | null;
  creators: number | null;
  approved_clips: number | null;
  ev: number;
  median_views: number;
  p_paid: number;
  p_100k: number;
  runway_days: number | null;
  momentum: number | null;
  evidence: "measured" | "thin" | "prior";
  flags: string[];
  notes: string[];
  source_links: string[];
  top_clips: { url: string; views: number; platform: string | null; title: string | null }[];
  requires_application: boolean;
};

export type ScoutState = {
  running: boolean;
  error: string | null;
  schedule: string | null;
  report: null | {
    generated_at: string;
    marketplaces: Record<string, number>;
    platforms: string[];
    errors: string[];
    ranked: ScoutCampaign[];
    unproven: ScoutCampaign[];
  };
};

/** What "Clip for this campaign" hands to the Add-a-source form. */
export type Prefill = { rights: string; proof: string; urls?: string[]; nonce: number };

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(path, { ...init, headers: { "X-ClipForge": "1", ...init.headers } });
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    const detail = body?.detail;
    throw new Error(
      typeof detail === "string" ? detail : Array.isArray(detail) ? detail.map((d) => d.msg).join("; ") : `Request failed (${res.status})`,
    );
  }
  return res.json();
}

export const get = <T>(path: string) => request<T>(path);
export const post = <T>(path: string, body?: unknown) =>
  request<T>(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body ?? {}) });
export const upload = <T>(path: string, form: FormData) => request<T>(path, { method: "POST", body: form });
const send = (method: string) => <T>(path: string, body?: unknown) =>
  request<T>(path, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body ?? {}) });
export const put = send("PUT");
export const patch = send("PATCH");
export const del = <T>(path: string) => request<T>(path, { method: "DELETE" });

export const fmtViews = (v: number) =>
  v >= 1e6 ? `${(v / 1e6).toFixed(1)}M` : v >= 1e3 ? `${(v / 1e3).toFixed(v >= 1e4 ? 0 : 1)}k` : `${Math.round(v)}`;
export const fmtUsd = (v: number) => `$${v.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

export const clipUrl = (c: Clip, kind: "video" | "srt" | "cover", download = false) =>
  `/api/clips/${c.source_id}/${c.clip_id}/${kind}?v=${c.version}${download ? "&download=true" : ""}`;
export const variantUrl = (c: Clip, n: number, download = false) =>
  `/api/clips/${c.source_id}/${c.clip_id}/variants/${n}?v=${c.version}${download ? "&download=true" : ""}`;

export type Payout = { usd: number; p_paid: number; cpm: number } | null;
export type Slot = { at: string; label: string; lift: number; predicted_views?: number; payout?: Payout };

export type PlanItem = {
  source_id: string;
  clip_id: string;
  title: string;
  platform: string;
  at: string;
  label: string;
  lift: number;
  score: number;
  predicted_views: number;
  payout: Payout;
  caption: string | null;
  title_text: string | null;
  hashtags: string[];
  variant: string;
};

export type Insight = { group: string; label: string; level: string; n: number; lift: number; confidence: "strong" | "medium" | "weak"; text: string };

export type Coach = {
  timezone: string;
  niche: string | null;
  plan: PlanItem[];
  heatmaps: Record<string, { matrix: number[][]; posts: number; confidence: string }>;
  insights: Insight[];
  hashtags: { tag: string; n: number; lift: number; verdict: "keep" | "drop" | "neutral" }[];
  engagement: {
    completion_pct: number | null;
    avg_watch_s: number | null;
    share_rate: number | null;
    comment_rate: number | null;
    save_rate: number | null;
    like_rate: number | null;
    posts_with_engagement: number;
  };
  cadence: { per_week: Record<string, number>; advice: string };
  learning: { active: boolean; posts: number; needed: number; weights: Record<string, number>; correlations: Record<string, number> };
  data: {
    posts: number;
    with_views: number;
    mature: number;
    approved: number;
    pending_review: number;
    view_factor: number;
    view_factor_source: string;
  };
  sources: { name: string; detail: string; url: string }[];
};

export type ClipCoach = {
  niche: { id: string; label: string; ideal_s: [number, number] };
  platforms: {
    platform: string;
    label: string;
    posted: boolean;
    slots: Slot[];
    confidence: string;
    variant: string;
    hashtags: string[];
    has_alt_caption: boolean;
  }[];
  caption_pick: "main" | "alt";
  caption_reason: string;
  hashtag_stats: Record<string, { tag: string; n: number; lift: number; verdict: string }>;
  originality: { score: number; of: number; verdict: string; checks: { id: string; label: string; ok: boolean }[] };
  tips: string[];
  score: number;
  learning_active: boolean;
};

export const PLATFORM_LABEL: Record<string, string> = { tiktok: "TikTok", instagram: "Instagram", youtube: "YouTube" };
export const fmtWhen = (iso: string) =>
  new Date(iso).toLocaleString(undefined, { weekday: "short", hour: "numeric", minute: "2-digit" });

/** The audience's time zone for posting advice (saved in this browser). "" = this computer's. */
export const AUDIENCE_TZS: [string, string][] = [
  ["", "This computer's time zone"],
  ["America/New_York", "US Eastern (most US viewers)"],
  ["America/Chicago", "US Central"],
  ["America/Denver", "US Mountain"],
  ["America/Los_Angeles", "US Pacific"],
  ["Europe/London", "UK"],
  ["Europe/Berlin", "Central Europe"],
  ["Asia/Kolkata", "India"],
  ["Australia/Sydney", "Australia East"],
];
export const getAudienceTz = () => localStorage.getItem("cf.audienceTz") ?? "";
export const setAudienceTz = (tz: string) => localStorage.setItem("cf.audienceTz", tz);
export const tzQuery = (tz = getAudienceTz()) => (tz ? `tz=${encodeURIComponent(tz)}` : "");
export const fmtSlot = (iso: string) =>
  new Date(iso).toLocaleString(undefined, { weekday: "short", hour: "numeric", minute: "2-digit" });

export type AutoCampaign = {
  url: string;
  title: string;
  brand: string | null;
  marketplace: string;
  likelihood: number;
  ev: number;
  p_paid: number;
  cpm: number;
  evidence: string;
  runway_days: number | null;
  links: string[];
  saved_links: string[];
  joined: boolean;
  platforms: string[];
};

export type Autopilot = {
  running: boolean;
  step: string | null;
  error: string | null;
  report_at: string | null;
  campaigns: AutoCampaign[];
  joined_count: number;
  settings: { videos: number; clips_per_video: number };
  last_run: null | {
    at: string;
    queued: { job_id: string; url: string; title: string; campaign: string; campaign_url: string; likelihood: number }[];
    needs_source: { title: string; url: string }[];
    skipped: { title: string; reason: string }[];
  };
};

// ---------------------------------------------------------------- shared vault (docs/VAULT.md)

export type VaultState = "in_vault" | "uploading" | "waiting" | "error" | "deleted" | "kept" | "off";
export type VaultMember = { id: string; name: string; role: "owner" | "member" };
export type VaultTeamMember = VaultMember & {
  clips: number;
  ready: number;
  posts: number;
  views: number;
  payout_usd: number;
  last_seen_at: string | null;
};
export type VaultOverview = {
  connected: boolean;
  url: string | null;
  from_env: boolean;
  auto_upload: boolean;
  member: VaultMember | null;
  team: { me: VaultMember; members: VaultTeamMember[]; storage: { used_bytes: number; free_bytes: number; disk_bytes: number } } | null;
  status: {
    phase: "idle" | "syncing" | "error" | "off";
    current: { key: string; title: string; sent: number; total: number } | null;
    last_sync_at: string | null;
    last_error: string | null;
    last_summary: { uploaded: number; updated: number; failed: number; posts: number; imported: number } | null;
  };
  counts: Partial<Record<VaultState, number>>;
  problems: { source_id: string; clip_id: string; title: string; error: string | null }[];
};
export const fmtBytes = (b: number) =>
  b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : b >= 1e6 ? `${Math.round(b / 1e6)} MB` : `${Math.max(1, Math.round(b / 1e3))} KB`;
