// A decorative engraving. Draw each changing contour against the same horizon.
export function ContourLandscape({ className }: { className: string }) {
  return (
    <svg className={className} viewBox="0 0 760 200" preserveAspectRatio="xMaxYMax slice" aria-hidden>
      <defs>
        <radialGradient id="fdg-halo">
          <stop stopColor="#c4ffcd" stopOpacity=".48" />
          <stop offset="1" stopColor="#34c795" stopOpacity="0" />
        </radialGradient>
        <linearGradient id="fdg-sun" x1="0" y1="0" x2="0" y2="1">
          <stop stopColor="#fbffde" />
          <stop offset="1" stopColor="#8deac1" />
        </linearGradient>
        <linearGradient id="fdg-mist" x1="0" y1="0" x2="0" y2="1">
          <stop stopColor="#50b392" />
          <stop offset=".75" stopColor="#115149" />
        </linearGradient>
        <linearGradient id="fdg-ridge">
          <stop stopColor="#489991" />
          <stop offset=".6" stopColor="#c6ffde" />
          <stop offset="1" stopColor="#66d7c4" />
        </linearGradient>
      </defs>
      <circle cx="529" cy="90" r="243" fill="url(#fdg-halo)" />
      <g fill="none" stroke="#b9f7d6" strokeWidth=".7">
        <circle cx="529" cy="90" r="73" opacity=".35" />
        <circle cx="529" cy="90" r="103" opacity=".35" strokeDasharray="1 5" />
        <circle cx="529" cy="90" r="137" opacity=".15" />
      </g>
      <circle cx="529" cy="90" r="46" fill="url(#fdg-sun)" />
      <path
        stroke="#dbffe6"
        opacity=".86"
        fill="none"
        strokeWidth="1.5"
        strokeLinecap="round"
        d="M363 48 q7 -1 12 4 q3 -7 10 -8 M402 35 q4 -1 8 3 q2 -5 7 -6 M349 30 q4 0 7 3 q2 -4 6 -5"
      />
      <path
        fill="url(#fdg-mist)"
        d="M130 166 Q249 132 306 101 T435 85 Q526 121 586 81 T760 37 V200 H130Z"
      />
      <g stroke="url(#fdg-ridge)" fill="none" strokeWidth=".9">
        {Array.from({ length: 25 }, (_, n) => (
          <path
            key={n}
            opacity={0.72 - n * 0.018}
            d={`M0 ${122 + n * 2} C147 ${59 + n * 6} 205 ${197 + n * 1.5} 348 ${113 + n * 3} S480 ${171 + n * 0.5} 608 ${80 + n * 3.5} Q679 ${27 + n * 6} 760 ${52 + n * 3}`}
          />
        ))}
      </g>
      <path fill="#105149" d="M0 142 Q120 182 218 118 T389 115 Q513 197 642 118 Q706 78 760 89 V200 H0Z" />
      <g fill="none" stroke="url(#fdg-ridge)" strokeWidth=".9">
        {Array.from({ length: 24 }, (_, n) => (
          <path
            key={n}
            opacity={0.8 - n * 0.024}
            d={`M0 ${142 + n * 3} Q120 ${182 + n} 218 ${118 + n * 4} T389 ${115 + n * 4} Q513 ${197 + n} 642 ${118 + n * 4} Q706 ${78 + n * 4} 760 ${89 + n * 3}`}
          />
        ))}
      </g>
      <path fill="#103934" d="M0 180 Q170 108 290 151 T570 161 Q687 119 760 140 V200 H0Z" />
      <g fill="none" stroke="url(#fdg-ridge)" strokeWidth=".9">
        {Array.from({ length: 14 }, (_, n) => (
          <path
            key={n}
            opacity={0.64 - n * 0.033}
            d={`M0 ${180 + n * 2} Q170 ${108 + n * 5} 290 ${151 + n * 4} T570 ${161 + n * 2} Q687 ${119 + n * 5} 760 ${140 + n * 5}`}
          />
        ))}
      </g>
    </svg>
  )
}
