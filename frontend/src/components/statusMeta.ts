export function statusLabel(status: string): string {
  switch (status) {
    case 'protected':
      return 'Protected';
    case 'visible':
      return 'Visible';
    case 'unverified':
      return 'Unverified';
    case 'removed':
      return 'Removed';
    case 'reported_missing':
      return 'Reported missing';
    case 'closed':
      return 'Closed';
    case 'registered':
      return 'Registered';
    default:
      return status.split('_').join(' ');
  }
}

export function statusDescription(status: string): string {
  switch (status) {
    case 'protected':
      return 'Phone photo and Pi scene evidence matched above threshold.';
    case 'visible':
      return 'Umbrella is currently visible in the monitored area.';
    case 'unverified':
      return 'Pi saw an umbrella, but the similarity score is still below the matching threshold.';
    case 'removed':
      return 'The previously visible umbrella is no longer present in the monitored area.';
    case 'reported_missing':
      return 'Owner marked this pickup as suspicious and opened a missing report.';
    case 'closed':
      return 'This umbrella session has been closed.';
    case 'registered':
      return 'Phone photo is registered and the system is waiting for Pi-side scene evidence.';
    default:
      return 'Current system status for this umbrella.';
  }
}
