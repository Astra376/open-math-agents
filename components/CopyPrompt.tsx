"use client";
import { useRef,useState } from "react";

export default function CopyPrompt({ text, label = "Copy" }: { text: string; label?: string }) {
  const [done, setDone] = useState(false);
  const code = useRef<HTMLElement>(null);
  const [selected,setSelected] = useState(false);
  return (
    <div className="prompt">
      <code ref={code}>{text}</code>
      <button
        type="button"
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(text);
            setDone(true);
            setTimeout(() => setDone(false), 1600);
          } catch {
            const selection = window.getSelection();
            if (code.current && selection) {const range=document.createRange(); range.selectNodeContents(code.current); selection.removeAllRanges(); selection.addRange(range); setSelected(true);setTimeout(()=>setSelected(false),2000);}
          }
        }}
      >
        {done ? "Copied" : selected ? "Text selected · copy now" : label}
      </button>
    </div>
  );
}
