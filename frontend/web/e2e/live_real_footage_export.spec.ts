import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync, rmSync } from 'node:fs';
import { expect, test } from '@playwright/test';

const live = process.env.MONTA_LIVE_E2E === 'true';
const REAL_CLIP_PATH = '/tmp/monta_e2e_real_clip.mp4';

test('live browser-to-export E2E with real 6s multi-scene MP4', async ({ page }, testInfo) => {
  test.skip(!live, 'Set MONTA_LIVE_E2E=true to run against live http://localhost:3000 + :8000 + Celery worker.');
  test.setTimeout(8 * 60 * 1000);

  const apiBase = process.env.NEXT_PUBLIC_API_BASE ?? 'http://localhost:8000/api/v1';
  const user = process.env.NEXT_PUBLIC_MONTA_USER ?? 'local';
  const headers = { 'X-MONTA-User': user };
  const title = `Real Footage E2E ${Date.now()}`;
  let projectId: string | null = null;

  try {
    // 1. Generate a real 6-second multi-scene test MP4 (3 distinct 2s visual+audio scenes)
    execFileSync('ffmpeg', [
      '-y', '-v', 'error',
      '-f', 'lavfi', '-i', 'testsrc2=size=1280x720:rate=24:duration=2',
      '-f', 'lavfi', '-i', 'smptehdbars=size=1280x720:rate=24:duration=2',
      '-f', 'lavfi', '-i', 'rgbtestsrc=size=1280x720:rate=24:duration=2',
      '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000:duration=2',
      '-f', 'lavfi', '-i', 'sine=frequency=523:sample_rate=48000:duration=2',
      '-f', 'lavfi', '-i', 'sine=frequency=659:sample_rate=48000:duration=2',
      '-filter_complex', '[0:v][3:a][1:v][4:a][2:v][5:a]concat=n=3:v=1:a=1[v][a]',
      '-map', '[v]', '-map', '[a]',
      '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
      '-c:a', 'aac', '-b:a', '128k',
      '-movflags', '+faststart',
      REAL_CLIP_PATH,
    ]);
    expect(existsSync(REAL_CLIP_PATH)).toBe(true);

    // 2. Open live studio UI and create project
    await page.goto('/');
    await expect(page.getByText(/API healthy|unavailable/).first()).toBeVisible({ timeout: 20_000 });
    await page.getByLabel('Project name').fill(title);
    await page.getByLabel('What should MONTA make?').fill(
      'Create a concise 5-second cinematic montage with hard cuts, clear scene pacing, natural colors, and clean audio.',
    );
    await page.getByLabel('Target platform').selectOption('youtube');
    await page.getByText('Fine tune the edit').click();
    await page.locator('input[type=number]').fill('5');
    await page.getByLabel('Captions').selectOption('None');
    await page.getByLabel(/Generated background music/).selectOption('off');
    await page.getByRole('button', { name: 'Create project' }).click();

    await expect(page.getByRole('heading', { name: title })).toBeVisible({ timeout: 20_000 });
    projectId = page.url().match(/\/projects\/([^/?#]+)/)?.[1] ?? null;
    expect(projectId).toBeTruthy();

    // 3. Upload the real MP4 clip via UI
    await page.locator('input[type=file]').setInputFiles({
      name: 'monta_e2e_real_clip.mp4',
      mimeType: 'video/mp4',
      buffer: readFileSync(REAL_CLIP_PATH),
    });
    await expect(page.getByText('accepted', { exact: true })).toBeVisible({ timeout: 60_000 });

    // 4. Trigger pipeline and wait for full upload -> analysis -> story -> timeline -> render -> critique completion
    const startBtn = page.getByRole('button', { name: 'Start processing' });
    await expect(startBtn).toBeEnabled({ timeout: 20_000 });
    await startBtn.click();

    const seenStages = new Set<string>();
    let finalDetail: Record<string, unknown> | null = null;
    await expect.poll(async () => {
      const response = await page.request.get(`${apiBase}/projects/${projectId}`, { headers });
      if (!response.ok()) return 'fetching';
      const detail = await response.json();
      finalDetail = detail;
      const latestJob = detail.jobs?.[0];
      if (latestJob?.stage) {
        seenStages.add(String(latestJob.stage));
      }
      if (detail.status) {
        seenStages.add(`project:${detail.status}`);
      }
      if (detail.status === 'complete' || detail.status === 'ready' || latestJob?.state === 'succeeded') {
        return 'succeeded';
      }
      if (detail.status === 'failed' || latestJob?.state === 'failed') {
        throw new Error(`Pipeline failed: ${latestJob?.error || detail.status_detail || 'unknown'}`);
      }
      return latestJob?.state || detail.status || 'processing';
    }, { timeout: 7 * 60 * 1000, intervals: [1500, 2500, 4000] }).toBe('succeeded');

    // 5. Verify pipeline stages completed in UI, promote candidate if needed, verify preview & download MP4
    for (const stageLabel of [
      'Uploaded',
      'Validating',
      'Analyzing',
      'Story building',
      'Timeline building',
      'Rendering',
      'Complete',
    ]) {
      await expect(page.getByRole('listitem').filter({ hasText: stageLabel }).filter({ hasText: 'Done' }).first())
        .toBeVisible({ timeout: 15_000 });
    }

    const promoteButton = page.getByRole('button', { name: 'Promote after review' });
    if (await promoteButton.isVisible().catch(() => false)) {
      await promoteButton.click();
    }

    const downloadLink = page.getByRole('link', { name: 'Download MP4' }).first();
    await expect(downloadLink).toBeVisible({ timeout: 30_000 });

    const preview = page.locator('video.render-video').first();
    if (await preview.isVisible({ timeout: 15_000 }).catch(() => false)) {
      await preview.evaluate(async (element) => {
        const video = element as HTMLVideoElement;
        if (video.readyState < 1) {
          await new Promise<void>((resolve, reject) => {
            video.addEventListener('loadedmetadata', () => resolve(), { once: true });
            video.addEventListener('error', () => reject(new Error('Browser could not decode rendered MP4.')), { once: true });
          });
        }
      });
      expect(await preview.evaluate((element) => (element as HTMLVideoElement).videoWidth)).toBeGreaterThan(0);
    }

    const downloadPromise = page.waitForEvent('download');
    await downloadLink.click();
    const download = await downloadPromise;
    const downloadedFile = testInfo.outputPath('monta_e2e_downloaded.mp4');
    await download.saveAs(downloadedFile);

    // 6. Verify downloaded MP4 passes ffprobe with valid H.264 video + AAC audio
    const probe = JSON.parse(execFileSync('ffprobe', [
      '-v', 'error',
      '-show_entries', 'stream=codec_type,codec_name,width,height,sample_rate,channels',
      '-show_entries', 'format=duration,size',
      '-of', 'json',
      downloadedFile,
    ], { encoding: 'utf8' }));

    const videoStream = probe.streams.find((s: { codec_type: string }) => s.codec_type === 'video');
    const audioStream = probe.streams.find((s: { codec_type: string }) => s.codec_type === 'audio');

    expect(videoStream).toBeTruthy();
    expect(videoStream.codec_name).toBe('h264');
    expect(videoStream.width).toBeGreaterThan(0);
    expect(videoStream.height).toBeGreaterThan(0);

    expect(audioStream).toBeTruthy();
    expect(audioStream.codec_name).toBe('aac');
    expect(Number(probe.format.duration)).toBeGreaterThan(0);

    console.log('LIVE_E2E_SUMMARY:', JSON.stringify({
      projectId,
      seenStages: Array.from(seenStages),
      video: {
        codec: videoStream.codec_name,
        width: videoStream.width,
        height: videoStream.height,
      },
      audio: {
        codec: audioStream.codec_name,
        sample_rate: audioStream.sample_rate,
        channels: audioStream.channels,
      },
      duration_s: Number(Number(probe.format.duration).toFixed(2)),
      size_bytes: Number(probe.format.size),
      job_state: (finalDetail as { jobs?: Array<{ state?: string }> } | null)?.jobs?.[0]?.state ?? 'succeeded',
    }));
  } finally {
    if (projectId) {
      await page.request.delete(`${apiBase}/projects/${projectId}`, { headers }).catch(() => undefined);
    }
    rmSync(REAL_CLIP_PATH, { force: true });
  }
});
