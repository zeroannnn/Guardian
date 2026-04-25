import { Link } from 'react-router-dom';
import type { Umbrella } from '../api';
import ImagePreview from './ImagePreview';
import StatusBadge from './StatusBadge';

type Props = {
  umbrella: Umbrella;
};

export default function UmbrellaCard({ umbrella }: Props) {
  const modeTone = umbrella.protection_mode === 'enhanced' ? 'enhanced' : 'basic';
  return (
    <article className="card umbrella-card">
      <div className="row-between">
        <div>
          <h3>Umbrella {umbrella.id.slice(0, 8)}</h3>
          <p className="muted">Zone {umbrella.zone ?? 'pending'} · checked in {new Date(umbrella.checkin_time).toLocaleString()}</p>
        </div>
        <div className="badge-stack">
          <StatusBadge status={umbrella.status} tone={umbrella.status === 'removed' || umbrella.status === 'reported_missing' ? 'danger' : 'neutral'} />
          <StatusBadge
            status={umbrella.protection_mode === 'enhanced' ? 'Enhanced: phone + Pi multi-modal' : 'Basic: Pi camera only'}
            tone={modeTone}
          />
        </div>
      </div>
      <div className="mini-grid">
        <ImagePreview src={umbrella.owner_photo_url} label="Owner photo" />
        <ImagePreview src={umbrella.scene_crop_url} label="Pi scene crop" />
      </div>
      <Link className="text-link" to={`/umbrella/${umbrella.id}`}>Open status</Link>
    </article>
  );
}

