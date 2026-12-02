import React from "react";

interface IconProps {
  size?: number;
}

export const MaanoMark: React.FC<IconProps> = ({ size = 20 }) => (
  <svg
    width={size}
    height={Math.round(size * 0.885)}
    viewBox="0 0 100 88.5"
    fill="currentColor"
    aria-hidden="true"
  >
    <path d="M50 0C55.5 0 60 4.5 60 10C60 14 58 17 58 21C58 28 62 33 68 36C73 38.5 77 40 77.5 44C78 47.5 76.5 50 77 53C77.5 60 82 68.6 89 71.5C95 74 100 76 100 80C100 84.7 96.2 88.5 91.5 88.5C84 88.5 78 78 70 78C62 78 57 86.5 50 86.5C43 86.5 38 78 30 78C22 78 16 88.5 8.5 88.5C3.8 88.5 0 84.7 0 80C0 76 5 74 11 71.5C18 68.6 22.5 60 23 53C23.5 50 22 47.5 22.5 44C23 40 27 38.5 32 36C38 33 42 28 42 21C42 17 40 14 40 10C40 4.5 44.5 0 50 0Z" />
  </svg>
);

export const MessageIcon: React.FC<IconProps> = ({ size = 14 }) => (
  <svg width={size} height={size} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.2" aria-hidden="true">
    <path d="M2 3h12v8H6l-4 3V3z" />
  </svg>
);

export const EyeIcon: React.FC<IconProps> = ({ size = 14 }) => (
  <svg width={size} height={size} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.2" aria-hidden="true">
    <path d="M1.5 8s2.5-4.5 6.5-4.5S14.5 8 14.5 8s-2.5 4.5-6.5 4.5S1.5 8 1.5 8z" />
    <circle cx="8" cy="8" r="2" />
  </svg>
);

export const ActivityIcon: React.FC<IconProps> = ({ size = 14 }) => (
  <svg width={size} height={size} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.2" aria-hidden="true">
    <path d="M1.5 8.5h3l2-5 3 9 2-4h3" />
  </svg>
);

export const LockIcon: React.FC<IconProps> = ({ size = 14 }) => (
  <svg width={size} height={size} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.2" aria-hidden="true">
    <rect x="3" y="7" width="10" height="7" />
    <path d="M5 7V5a3 3 0 0 1 6 0v2" />
  </svg>
);

export const PlusIcon: React.FC<IconProps> = ({ size = 14 }) => (
  <svg width={size} height={size} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.2" aria-hidden="true">
    <path d="M8 2.5v11M2.5 8h11" />
  </svg>
);

export const BranchIcon: React.FC<IconProps> = ({ size = 14 }) => (
  <svg width={size} height={size} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.2" aria-hidden="true">
    <circle cx="4.5" cy="3.5" r="1.5" />
    <circle cx="4.5" cy="12.5" r="1.5" />
    <circle cx="11.5" cy="6.5" r="1.5" />
    <path d="M4.5 5v6M4.5 10.5c0-2 7-1 7-2.5" />
  </svg>
);

export const ThemeIcon: React.FC<IconProps> = ({ size = 14 }) => (
  <svg width={size} height={size} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.2" aria-hidden="true">
    <circle cx="8" cy="8" r="5" />
    <path d="M8 3v10" />
  </svg>
);

export const HashIcon: React.FC<IconProps> = ({ size = 14 }) => (
  <svg width={size} height={size} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.2" aria-hidden="true">
    <path d="M6 2.5L4.5 13.5M11.5 2.5L10 13.5M2.5 6h11M2 10h11" />
  </svg>
);
