type Props = {
  status: string;
  tone?: 'basic' | 'enhanced' | 'danger' | 'neutral';
};

export default function StatusBadge({ status, tone = 'neutral' }: Props) {
  return <span className={`badge badge-${tone}`}>{status.split('_').join(' ')}</span>;
}
