import { assetUrl } from '../api';

type Props = {
  src?: string | null;
  label: string;
};

export default function ImagePreview({ src, label }: Props) {
  const resolved = assetUrl(src);
  return (
    <div className="image-preview">
      <div className="image-label">{label}</div>
      {resolved ? <img src={resolved} alt={label} /> : <div className="empty-image">No image yet</div>}
    </div>
  );
}

