'use client';

import { ExternalLink, TriangleAlert } from 'lucide-react';

function safeSource(value, ...hostnames) {
  try {
    const url = new URL(value);
    return url.protocol === 'https:' && hostnames.includes(url.hostname) && !url.username && !url.password && !url.port ? url.href : null;
  } catch {
    return null;
  }
}

function plainText(value) {
  return String(value || '').replace(/<[^>]*>/g, ' ').replace(/&(?:amp|#38);/gi, '&').replace(/\s+/g, ' ').trim();
}

export default function WikimediaDetails({ entity }) {
  const details = entity.wikimedia && typeof entity.wikimedia === 'object' ? entity.wikimedia : null;
  if (!details) return <section className="wikimedia-details" aria-label="Wikimedia information"><p className="wikimedia-warning" role="status"><TriangleAlert size={14} /> No Wikidata</p></section>;
  const wikipedia = safeSource(details?.wikipedia_url, 'en.wikipedia.org');
  const wikidata = safeSource(details?.wikidata_url, 'www.wikidata.org');
  const image = safeSource(details?.image_url, 'upload.wikimedia.org', 'thumb.wikimedia.org');
  const imageSource = safeSource(details?.image_source, 'commons.wikimedia.org');
  return <section className="wikimedia-details" aria-label="Wikimedia information">
    <div className="wikimedia-heading"><h3>Wikimedia</h3><span>External knowledge</span></div>
    {image && <figure className="wikimedia-figure">
      <img className="wikimedia-image" src={image} alt={entity.name || ''} referrerPolicy="no-referrer" />
      {imageSource && <figcaption><a href={imageSource} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">{[plainText(details.image_artist), plainText(details.image_license)].filter(Boolean).join(' · ')} / Commons <ExternalLink size={12} /></a></figcaption>}
    </figure>}
    {details?.wikidata_description && <p className="wikimedia-description">{details.wikidata_description}</p>}
    {(wikidata || wikipedia) && <div className="wikimedia-links">{wikidata && <a href={wikidata} target="_blank" rel="noopener noreferrer">Wikidata <ExternalLink size={12} /></a>}{wikipedia && <a href={wikipedia} target="_blank" rel="noopener noreferrer">Wikipedia <ExternalLink size={12} /></a>}</div>}
    {details?.wikipedia_summary && <div className="wikimedia-summary"><h4>Overview</h4><p>{details.wikipedia_summary}</p></div>}
  </section>;
}