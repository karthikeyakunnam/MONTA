'use client';

/**
 * Home — MONTA Studio Director Console & Project Library.
 */

import { useCallback, useEffect, useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { createProject, listProjects, type Project } from '@/lib/api';
import { ErrorBanner, toFailure, type Failure } from '@/components/ErrorBanner';
import { Badge } from '@/components/Badge';
import { projectStatusMeta } from '@/lib/status';

const PLATFORMS: Array<{ value: string; label: string }> = [
  { value: 'instagram', label: 'Instagram (9:16 reel)' },
  { value: 'tiktok', label: 'TikTok (9:16)' },
  { value: 'youtube_short', label: 'YouTube Short (9:16)' },
  { value: 'youtube', label: 'YouTube (16:9)' },
  { value: 'general', label: 'General / no platform rules' },
];

const DIRECTOR_PRESETS: Array<{
  label: string;
  tag: string;
  title: string;
  platform: string;
  prompt: string;
  duration?: string;
  colorGrade?: string;
}> = [
  {
    label: 'A24 Moody Film',
    tag: 'Slow · Dark',
    title: 'A24 Midnight Cut',
    platform: 'instagram',
    prompt: 'a24 style short film, dramatic and slow, dark shadows, lingering atmospheric shots that build quietly to an emotional climax',
    colorGrade: 'dark',
  },
  {
    label: 'Movie Trailer',
    tag: 'Epic · 30s',
    title: 'Epic Action Trailer',
    platform: 'instagram',
    prompt: 'make it like a movie trailer, epic, dramatic, 30 seconds, relentless build to the hero peak with cinematic impact',
    duration: '30',
    colorGrade: 'orange_teal',
  },
  {
    label: 'Tokyo Night Walk',
    tag: 'Calm · Neon',
    title: 'Tokyo Neon Drift',
    platform: 'instagram',
    prompt: 'cinematic tokyo night walk, calm and moody, neon colors, slow contemplative cuts with smooth flow',
    colorGrade: 'neon',
  },
  {
    label: 'Romantic Wedding',
    tag: 'Emotional · 60s',
    title: 'Our Wedding Film',
    platform: 'youtube',
    prompt: 'our wedding day, emotional and romantic, vows, 60 seconds, soft piano, gentle pacing that lets every moment breathe',
    duration: '60',
    colorGrade: 'warm',
  },
  {
    label: 'Hype Gym Reel',
    tag: 'Fast · Punchy',
    title: 'Leg Day Hype',
    platform: 'tiktok',
    prompt: 'aggressive gym transformation reel, start dark and intense, build into fast hard-hitting beat cuts on the heaviest lifts',
    duration: '25',
    colorGrade: 'high_contrast',
  },
];

const PROMPT_MAX = 4000;
const PROMPT_MIN = 3;
const COLOR_GRADES = ['natural', 'vibrant', 'warm', 'cool', 'dark', 'orange_teal', 'bw', 'vintage', 'neon', 'high_contrast'];
const CAPTION_STYLES = ['None', 'Minimal', 'Nike', 'Gymshark', 'David Goggins', 'Cinematic Documentary', 'Motivational', 'Alpha Mindset'];
const MUSIC_STYLES = ['epic orchestral', 'hard trap', 'cinematic trailer', 'emotional piano', 'hybrid cinematic', 'sports anthem', 'lo-fi', 'acoustic', 'electronic', 'ambient'];

export default function HomePage() {
  const router = useRouter();
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [listFailure, setListFailure] = useState<Failure | null>(null);
  const [title, setTitle] = useState('');
  const [prompt, setPrompt] = useState('');
  const [platform, setPlatform] = useState('instagram');
  const [duration, setDuration] = useState('');
  const [colorGrade, setColorGrade] = useState('');
  const [captionStyle, setCaptionStyle] = useState('');
  const [musicStyle, setMusicStyle] = useState('');
  const [addMusic, setAddMusic] = useState<boolean | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [createFailure, setCreateFailure] = useState<Failure | null>(null);

  const load = useCallback(async () => {
    try {
      setProjects(await listProjects());
      setListFailure(null);
    } catch (error) {
      setProjects([]);
      setListFailure(toFailure(error, 'Loading your projects'));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const canSubmit = title.trim().length > 0 && prompt.trim().length >= PROMPT_MIN && !submitting;

  const applyPreset = (preset: (typeof DIRECTOR_PRESETS)[number]) => {
    if (!title.trim()) setTitle(preset.title);
    setPrompt(preset.prompt);
    setPlatform(preset.platform);
    setDuration(preset.duration ?? '');
    setColorGrade(preset.colorGrade ?? '');
  };

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!canSubmit) return;
    setSubmitting(true);
    setCreateFailure(null);
    try {
      const project = await createProject({
        title: title.trim(),
        prompt: prompt.trim(),
        target_platform: platform,
        edit_options: {
          target_duration_s: duration ? Number(duration) : null,
          color_grade: colorGrade || null,
          caption_style: captionStyle || null,
          music_style: musicStyle || null,
          add_music: addMusic,
        },
      });
      router.push(`/projects/${project.id}`);
    } catch (error) {
      const failure = toFailure(error, 'Creating the project');
      setCreateFailure({ ...failure, onRetry: () => void submit(event) });
      setSubmitting(false);
    }
  };

  return (
    <>
      <section className="hero-banner">
        <div className="hero-eyebrow">
          <span className="pulse-dot" aria-hidden="true" />
          Autonomous Story · Vision · Audio · FFmpeg Studio
        </div>
        <h1 className="page-title hero-title">New project</h1>
        <p className="page-sub hero-sub">
          Describe the mood, pacing, and story you envision — MONTA analyzes your footage, composes the arc, grades color, syncs audio, and renders a cinema-ready cut.
        </p>
        <div className="capability-strip">
          <span className="cap-chip">100% Golden Benchmarked</span>
          <span className="cap-chip">Calm-Pacing Story Architect</span>
          <span className="cap-chip">Local &amp; Cloud Vision</span>
          <span className="cap-chip">Whisper Word-Aligned Captions</span>
        </div>
      </section>

      {createFailure && (
        <div style={{ marginTop: 16 }}>
          <ErrorBanner failure={createFailure} onDismiss={() => setCreateFailure(null)} />
        </div>
      )}

      <form className="card composer-card" style={{ marginTop: 20 }} onSubmit={submit}>
        <div className="preset-bar">
          <span className="preset-label">Director presets</span>
          <div className="preset-chips">
            {DIRECTOR_PRESETS.map((preset) => (
              <button
                key={preset.label}
                type="button"
                className="preset-chip"
                onClick={() => applyPreset(preset)}
              >
                <span className="preset-chip-title">{preset.label}</span>
                <span className="preset-chip-tag">{preset.tag}</span>
              </button>
            ))}
          </div>
        </div>

        <div className="composer-top-grid">
          <label className="field">
            <span>Project name</span>
            <input
              type="text"
              value={title}
              maxLength={200}
              placeholder="Bali trip, June"
              onChange={(e) => setTitle(e.target.value)}
              required
            />
          </label>

          <label className="field">
            <span>Target platform</span>
            <select value={platform} onChange={(e) => setPlatform(e.target.value)}>
              {PLATFORMS.map((p) => (
                <option key={p.value} value={p.value}>
                  {p.label}
                </option>
              ))}
            </select>
          </label>
        </div>

        <label className="field">
          <span>What should MONTA make?</span>
          <textarea
            value={prompt}
            maxLength={PROMPT_MAX}
            rows={4}
            placeholder="Make a punchy 30-second reel from my Bali footage. Start with the sunrise, build to the waterfall jump, keep it upbeat and cut on the beat. Nothing slow at the start."
            onChange={(e) => setPrompt(e.target.value)}
            required
          />
          <div className="char-count">
            {prompt.length} / {PROMPT_MAX}
            {prompt.trim().length > 0 && prompt.trim().length < PROMPT_MIN && ' — say a little more'}
          </div>
        </label>

        <details className="edit-options">
          <summary>Fine tune the edit <span className="muted">· duration, look, audio and captions</span></summary>
          <div className="grid cols-2" style={{ marginTop: 14 }}>
            <label className="field">
              <span>Target duration <span className="muted">(optional)</span></span>
              <div className="input-suffix">
                <input
                  type="number"
                  min="5"
                  max="600"
                  step="1"
                  value={duration}
                  placeholder="Choose automatically"
                  onChange={(e) => setDuration(e.target.value)}
                />
                <span>sec</span>
              </div>
            </label>
            <label className="field">
              <span>Aspect ratio</span>
              <input value={['instagram', 'tiktok', 'youtube_short'].includes(platform) ? '9:16 · vertical' : '16:9 · landscape'} readOnly />
            </label>
            <label className="field">
              <span>Color grade</span>
              <select value={colorGrade} onChange={(e) => setColorGrade(e.target.value)}>
                <option value="">Choose from the footage</option>
                {COLOR_GRADES.map((value) => (
                  <option key={value} value={value}>{value.replace('_', ' ')}</option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>Captions</span>
              <select value={captionStyle} onChange={(e) => setCaptionStyle(e.target.value)}>
                <option value="">Use the prompt</option>
                {CAPTION_STYLES.map((value) => (
                  <option key={value} value={value}>{value === 'None' ? 'Off' : value}</option>
                ))}
              </select>
              <span className="muted">Burned into the video using local Whisper transcription.</span>
            </label>
            <label className="field">
              <span>Music style</span>
              <select value={musicStyle} onChange={(e) => setMusicStyle(e.target.value)} disabled={!addMusic}>
                <option value="">Choose from the prompt</option>
                {MUSIC_STYLES.map((value) => (
                  <option key={value} value={value}>{value}</option>
                ))}
              </select>
            </label>
            <label className="check-field">
              <span><strong>Generated background music</strong><small>Original clip audio is kept.</small></span>
              <select
                value={addMusic === null ? 'prompt' : addMusic ? 'on' : 'off'}
                onChange={(e) => setAddMusic(e.target.value === 'prompt' ? null : e.target.value === 'on')}
              >
                <option value="prompt">Follow the brief</option>
                <option value="on">Add music</option>
                <option value="off">No added music</option>
              </select>
            </label>
          </div>
          <p className="muted" style={{ fontSize: 12.5, marginBottom: 0 }}>
            Exports are MP4. Platform selection sets the framing and applies that platform’s export profile.
          </p>
        </details>

        <div className="composer-actions">
          <button type="submit" className="btn btn-hero" disabled={!canSubmit}>
            {submitting ? 'Creating…' : 'Create project'}
          </button>
          <span className="muted" style={{ fontSize: 12.5 }}>
            Next step: drop in your clips and watch MONTA direct your cut live.
          </span>
        </div>
      </form>

      <section className="section">
        <div className="section-head">
          <h2>Your projects</h2>
          {projects && <span className="hint">{projects.length} total</span>}
        </div>

        {listFailure && <ErrorBanner failure={{ ...listFailure, onRetry: () => void load() }} />}

        {projects === null ? (
          <div className="empty">Loading…</div>
        ) : projects.length === 0 ? (
          <div className="empty">{listFailure ? 'Could not load projects.' : 'Nothing here yet — create your first project above.'}</div>
        ) : (
          <ul className="project-list">
            {projects.map((project) => {
              const meta = projectStatusMeta(project.status);
              return (
                <li key={project.id}>
                  <Link href={`/projects/${project.id}`}>
                    <div className="title-row">
                      <span className="t">{project.title}</span>
                      <span className="clip-pill">
                        {project.clip_count} {project.clip_count === 1 ? 'clip' : 'clips'}
                      </span>
                      <Badge tone={meta.tone}>{meta.label}</Badge>
                    </div>
                    {project.raw_prompt && <div className="prompt">{project.raw_prompt}</div>}
                    <div className="project-card-foot">
                      <span className="mono">{project.target_platform || 'studio'}</span>
                      <span className="open-cue">Open workspace →</span>
                    </div>
                  </Link>
                </li>
              );
            })}
          </ul>
        )}
      </section>
    </>
  );
}
