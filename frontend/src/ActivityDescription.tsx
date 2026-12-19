import { useId, useLayoutEffect, useRef, useState } from 'react';

export function ActivityDescription({ text }: { text: string }) {
  const id = useId();
  const paragraph = useRef<HTMLParagraphElement>(null);
  const [expanded, setExpanded] = useState(false);
  const [overflow, setOverflow] = useState(false);

  useLayoutEffect(() => setExpanded(false), [text]);
  useLayoutEffect(() => {
    const element = paragraph.current;
    if (!element || expanded) return;
    const measure = () => setOverflow(element.scrollHeight > element.clientHeight + 1);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [text, expanded]);

  return <div className="activity-description">
    <p ref={paragraph} id={id} className={expanded ? undefined : 'collapsed'}>{text}</p>
    {(expanded || overflow) && <button type="button" aria-expanded={expanded} aria-controls={id}
      onClick={() => setExpanded(!expanded)}>{expanded ? 'Свернуть' : 'Показать полностью'}</button>}
  </div>;
}
