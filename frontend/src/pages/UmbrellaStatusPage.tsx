import { useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import { api, type Umbrella } from '../api';
import EventTimeline from '../components/EventTimeline';
import ImagePreview from '../components/ImagePreview';
import StatusBadge from '../components/StatusBadge';
import { statusDescription, statusLabel } from '../components/statusMeta';

function readOwnerSession(umbrellaId: string): string | null {
  try {
    return localStorage.getItem(`grSession_${umbrellaId}`);
  } catch {
    return null;
  }
}

export default function UmbrellaStatusPage() {
  const { id } = useParams();
  const [umbrella, setUmbrella] = useState<Umbrella | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [ownerSessionId, setOwnerSessionId] = useState<string | null>(null);

  useEffect(() => {
    if (id) setOwnerSessionId(readOwnerSession(id));
  }, [id]);

  async function load() {
    if (!id) return;
    try {
      setUmbrella(await api.getUmbrella(id));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load umbrella');
    }
  }

  useEffect(() => {
    load();
    const timer = window.setInterval(load, 4000);
    return () => window.clearInterval(timer);
  }, [id]);

  const isOwner = !!umbrella && !!ownerSessionId && ownerSessionId === umbrella.session_id;

  async function reportMissing() {
    if (!id || !ownerSessionId) return;
    try {
      await api.reportMissing(id, ownerSessionId);
      setMessage('Missing report opened.');
      await load();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'Could not file report');
    }
  }

  async function close() {
    if (!id || !ownerSessionId) return;
    try {
      const result = await api.closeUmbrella(id, ownerSessionId);
      setUmbrella(result);
      setMessage('Umbrella/session closed.');
    } catch (err) {
      setMessage(err instanceof Error ? err.message : 'Could not close');
    }
  }

  if (error) return <main className="page"><div className="error-box">{error}</div></main>;
  if (!umbrella) return <main className="page"><p>Loading umbrella...</p></main>;

  const isAlarmed = umbrella.status === 'removed' || umbrella.status === 'reported_missing';
  const isVerified = umbrella.status === 'protected';
  const similarity = typeof umbrella.metadata?.similarity === 'number'
    ? (umbrella.metadata.similarity as number)
    : null;
  const systemStatus = statusLabel(umbrella.status);
  const ownerAnnotatedUrl = umbrella.metadata?.owner_annotated_url as string | undefined;
  const sceneAnnotatedUrl = umbrella.metadata?.scene_annotated_url as string | undefined;
  const ownerCompareSrc = ownerAnnotatedUrl ?? umbrella.owner_photo_url;
  const sceneCompareSrc = sceneAnnotatedUrl ?? umbrella.scene_crop_url;

  return (
    <main className="page">
      <section className="card">
        <div className="row-between">
          <div>
            <p className="eyebrow">Owner status</p>
            <h1>Umbrella {umbrella.id.slice(0, 8)}</h1>
          </div>
          <div className="badge-stack">
            <StatusBadge status={umbrella.status} tone={isAlarmed ? 'danger' : 'neutral'} />
            {isVerified ? <StatusBadge status="Verified by vision match" tone="enhanced" /> : null}
          </div>
        </div>

        {!isOwner ? (
          <div className="info-box">
            You&apos;re viewing as a visitor. Only the original owner&apos;s device (the one that
            scanned the QR and registered this umbrella) can close or report missing.
          </div>
        ) : null}

        {umbrella.status === 'removed' && isOwner ? (
          <div className="warning-panel">
            Your umbrella appears to have been picked up. If this was you, no action is needed.
            <button className="danger-button" onClick={reportMissing}>This wasn&apos;t me</button>
          </div>
        ) : null}

        {message ? <div className="info-box">{message}</div> : null}

        <div className="info-box">
          <strong>System status: {systemStatus}</strong>
          <p>{statusDescription(umbrella.status)}</p>
        </div>

        <div className="detail-grid">
          <div><strong>Status code</strong><p>{umbrella.status}</p></div>
          <div><strong>Evidence sources</strong><p>{umbrella.evidence_sources.join(', ') || 'waiting for Pi camera'}</p></div>
          <div><strong>Zone</strong><p>{umbrella.zone ?? 'pending'}</p></div>
          <div><strong>Check-in time</strong><p>{new Date(umbrella.checkin_time).toLocaleString()}</p></div>
          <div><strong>Removed time</strong><p>{umbrella.removed_time ? new Date(umbrella.removed_time).toLocaleString() : 'n/a'}</p></div>
          {similarity !== null ? (
            <div>
              <strong>Vision similarity</strong>
              <p>{similarity.toFixed(3)} {isVerified ? '(verified)' : '(below threshold)'}</p>
            </div>
          ) : null}
        </div>

        <div className="image-grid">
          <ImagePreview src={ownerCompareSrc} label="Owner photo used for similarity" />
          <ImagePreview src={sceneCompareSrc} label="Pi scene used for similarity" />
          <ImagePreview src={umbrella.owner_photo_url} label="Original owner photo" />
          <ImagePreview src={umbrella.scene_crop_url} label="Original Pi scene" />
        </div>

        {isOwner ? (
          <button className="secondary-button" onClick={close}>Close / I got it back</button>
        ) : null}
      </section>

      <section className="card">
        <h2>Related events</h2>
        <EventTimeline events={umbrella.recent_events ?? []} />
      </section>
    </main>
  );
}
