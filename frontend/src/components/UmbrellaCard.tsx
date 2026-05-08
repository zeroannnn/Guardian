import { Link } from 'react-router-dom';
import type { Umbrella } from '../api';
import ImagePreview from './ImagePreview';
import StatusBadge from './StatusBadge';
import { statusDescription, statusLabel } from './statusMeta';

type Props = {
  umbrella: Umbrella;
};

export default function UmbrellaCard({ umbrella }: Props) {
  const isVerified = umbrella.status === 'protected';
  const isAlarmed = umbrella.status === 'removed' || umbrella.status === 'reported_missing';
  const similarity = typeof umbrella.metadata?.similarity === 'number'
    ? (umbrella.metadata.similarity as number)
    : null;
  const systemStatus = statusLabel(umbrella.status);
  const ownerCompareSrc = (umbrella.metadata?.owner_annotated_url as string | undefined) ?? umbrella.owner_photo_url;
  const sceneCompareSrc = (umbrella.metadata?.scene_annotated_url as string | undefined) ?? umbrella.scene_crop_url;

  return (
    <article className="card umbrella-card">
      <div className="row-between">
        <div>
          <h3>Umbrella {umbrella.id.slice(0, 8)}</h3>
          <p className="muted">Zone {umbrella.zone ?? 'pending'} · checked in {new Date(umbrella.checkin_time).toLocaleString()}</p>
        </div>
        <div className="badge-stack">
          <StatusBadge status={umbrella.status} tone={isAlarmed ? 'danger' : 'neutral'} />
          {isVerified ? <StatusBadge status="Verified by vision" tone="enhanced" /> : null}
        </div>
      </div>
      <p className="muted"><strong>System status:</strong> {systemStatus}</p>
      <p className="muted">{statusDescription(umbrella.status)}</p>
      {similarity !== null ? (
        <p className="muted">Vision similarity {similarity.toFixed(3)}</p>
      ) : null}
      <div className="mini-grid">
        <ImagePreview src={ownerCompareSrc} label="Owner photo used for similarity" />
        <ImagePreview src={sceneCompareSrc} label="Pi scene used for similarity" />
      </div>
      <Link className="text-link" to={`/umbrella/${umbrella.id}`}>Open status</Link>
    </article>
  );
}
