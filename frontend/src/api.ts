export const API_BASE = import.meta.env.VITE_API_BASE ?? 'http://localhost:8000';

export type Session = {
  id: string;
  status: string;
  user_name?: string | null;
  email?: string | null;
  phone_photo_url?: string | null;
  linked_umbrella_id?: string | null;
};

export type Umbrella = {
  id: string;
  session_id: string;
  status: string;
  protection_mode: 'enhanced' | string;
  evidence_sources: string[];
  zone?: string | null;
  owner_photo_url?: string | null;
  scene_crop_url?: string | null;
  checkin_time: string;
  removed_time?: string | null;
  last_seen_time?: string | null;
  features?: Record<string, unknown> | null;
  metadata?: Record<string, unknown> | null;
  recent_events?: PiEvent[];
};

export type PiEvent = {
  id: string;
  event_id?: string;
  node_id: string;
  event_type: string;
  umbrella_id?: string | null;
  session_id?: string | null;
  zone?: string | null;
  timestamp: string;
  image_url?: string | null;
  metadata?: Record<string, unknown> | null;
};

export type DashboardSummary = {
  total_umbrellas: number;
  protected_umbrellas: number;
  visible_umbrellas: number;
  verified_umbrellas: number;
  removed_umbrellas: number;
  missing_reports: number;
  pi_events_today: number;
  enhanced_mode_count: number;
};

export type SessionCreate = {
  user_name: string;
  email: string;
};

type PhotoPresign = {
  session_id: string;
  put_url: string;
  object_key: string;
  public_url: string;
  expires_at: string;
  content_type: string;
  required_headers: Record<string, string>;
};

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
    this.name = 'ApiError';
  }
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, options);
  if (!response.ok) {
    const text = await response.text();
    let message = text || `Request failed: ${response.status}`;
    // FastAPI errors come back as {"detail": "..."} — surface just the detail.
    try {
      const parsed = JSON.parse(text);
      if (parsed && typeof parsed.detail === 'string') {
        message = parsed.detail;
      }
    } catch {
      // not JSON, leave message as-is
    }
    throw new ApiError(response.status, message);
  }
  return response.json() as Promise<T>;
}

export function assetUrl(url?: string | null): string | undefined {
  if (!url) return undefined;
  if (url.startsWith('http://') || url.startsWith('https://')) return url;
  return `${API_BASE}${url}`;
}

export const api = {
  createSession: (body: SessionCreate) =>
    request<Session>('/api/sessions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  uploadPhoto: async (sessionId: string, file: File) => {
    // Two paths:
    //   1. Cloud (AWS Lambda Function URL: 6 MiB request cap) — presign + direct
    //      PUT to S3 + PATCH to record.
    //   2. Local dev (LocalStorage backend returns 501 on /photo/presign) —
    //      fall back to the multipart upload path.
    type CommitResponse = { session_id: string; phone_photo_url: string; status: string };
    const contentType = file.type || 'image/jpeg';

    let presigned: PhotoPresign | null = null;
    try {
      presigned = await request<PhotoPresign>(`/api/sessions/${sessionId}/photo/presign`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ content_type: contentType }),
      });
    } catch (err) {
      if (!(err instanceof ApiError) || err.status !== 501) throw err;
      // 501 = backend storage doesn't support presign (local dev). Fall through.
    }

    if (presigned) {
      const putResp = await fetch(presigned.put_url, {
        method: 'PUT',
        headers: presigned.required_headers,
        body: file,
      });
      if (!putResp.ok) {
        throw new ApiError(putResp.status, `S3 PUT failed: ${putResp.status} ${putResp.statusText}`);
      }
      return request<CommitResponse>(`/api/sessions/${sessionId}/photo`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ object_key: presigned.object_key }),
      });
    }

    const data = new FormData();
    data.append('file', file);
    return request<CommitResponse>(`/api/sessions/${sessionId}/photo`, {
      method: 'POST',
      body: data,
    });
  },
  registerUmbrella: (sessionId: string) =>
    request<{ umbrella_id: string; protection_mode: string; message: string }>(`/api/sessions/${sessionId}/register`, {
      method: 'POST',
    }),
  getUmbrella: (umbrellaId: string) => request<Umbrella>(`/api/umbrellas/${umbrellaId}`),
  reportMissing: (umbrellaId: string, sessionId: string) =>
    request(`/api/umbrellas/${umbrellaId}/report-missing`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Session-Id': sessionId },
      body: JSON.stringify({ note: 'Reported from owner status page' }),
    }),
  closeUmbrella: (umbrellaId: string, sessionId: string) =>
    request<Umbrella>(`/api/umbrellas/${umbrellaId}/close`, {
      method: 'POST',
      headers: { 'X-Session-Id': sessionId },
    }),
  dashboardSummary: () => request<DashboardSummary>('/api/dashboard/summary'),
  dashboardEvents: () => request<PiEvent[]>('/api/dashboard/events'),
  dashboardUmbrellas: () => request<Umbrella[]>('/api/dashboard/umbrellas'),
};
