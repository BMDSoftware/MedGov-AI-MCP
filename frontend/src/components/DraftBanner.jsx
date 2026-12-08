import './DraftBanner.css';

/**
 * Warning shown on top of every AI-generated report, marking it as a draft
 * that still needs review by a qualified clinician.
 */
function DraftBanner() {
  return (
    <div className="draft-banner" role="note">
      <span className="draft-banner-label">DRAFT</span>
      <span className="draft-banner-text">
        AI-generated report. Not validated. Must be reviewed by a qualified clinician before any clinical use.
      </span>
    </div>
  );
}

export default DraftBanner;
