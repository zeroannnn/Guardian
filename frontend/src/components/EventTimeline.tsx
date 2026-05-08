import type { PiEvent } from '../api';
import ImagePreview from './ImagePreview';
import StatusBadge from './StatusBadge';

type Props = {
  events: PiEvent[];
};

function nodeLabel(nodeId: string): string {
  if (nodeId === 'ground_guardian') return 'Ground Guardian';
  if (nodeId === 'exit_guardian') return 'Exit Guardian';
  return nodeId;
}

export default function EventTimeline({ events }: Props) {
  if (!events.length) return <p className="muted">No Pi events yet.</p>;
  return (
    <div className="timeline">
      {events.map((event) => (
        <article className="timeline-item" key={event.id}>
          <div className="timeline-dot" />
          <div className="timeline-body">
            <div className="row-between">
              <div>
                <strong>{nodeLabel(event.node_id)}</strong>
                <p className="muted">{new Date(event.timestamp).toLocaleString()} · Zone {event.zone ?? 'n/a'}</p>
              </div>
              <StatusBadge status={event.event_type} tone={event.event_type === 'object_removed' ? 'danger' : 'neutral'} />
            </div>
            {event.umbrella_id ? <p className="mono">umbrella_id: {event.umbrella_id}</p> : <p className="muted">Passive event</p>}
            <ImagePreview
              src={(event.metadata?.annotated_image_url as string | undefined) ?? event.image_url}
              label={(event.metadata?.annotated_image_url as string | undefined) ? 'Event image with boxes' : 'Event image'}
            />
          </div>
        </article>
      ))}
    </div>
  );
}
