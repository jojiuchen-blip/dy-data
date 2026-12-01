import { useEffect, useId, useState, type ChangeEvent, type DragEvent } from "react";
import { SolarIcon } from "../SolarIcon";

export interface FileDropzoneProps {
  accept?: string;
  ariaLabel?: string;
  className?: string;
  disabled?: boolean;
  fileName?: string | null;
  hint?: string;
  id?: string;
  inputKey?: string | number;
  label: string;
  onFileChange: (file: File | null) => void;
  placeholder?: string;
  triggerLabel?: string;
}

function acceptsFile(file: File, formats: readonly string[]): boolean {
  const name = file.name.toLowerCase();
  const mimeType = file.type.toLowerCase();
  return formats.length === 0 || formats.some((format) => {
    if (format.startsWith(".")) return name.endsWith(format);
    if (format.endsWith("/*")) return mimeType.startsWith(format.slice(0, -1));
    return mimeType === format;
  });
}

export function FileDropzone({
  accept,
  ariaLabel,
  className,
  disabled = false,
  fileName,
  hint = "支持点击选择或拖拽上传",
  id,
  inputKey,
  label,
  onFileChange,
  placeholder = "选择待上传文件",
  triggerLabel = "选择文件",
}: FileDropzoneProps) {
  const generatedId = useId();
  const fieldId = id ?? generatedId;
  const selectionId = `${fieldId}-selection`;
  const hintId = `${fieldId}-hint`;
  const errorId = `${fieldId}-error`;
  const formats = (accept ?? "")
    .split(",")
    .map((format) => format.trim().toLowerCase())
    .filter(Boolean);
  const [dragging, setDragging] = useState(false);
  const [formatRejected, setFormatRejected] = useState(false);

  useEffect(() => {
    setFormatRejected(false);
  }, [accept, inputKey]);

  const selectFile = (file: File | null) => {
    if (disabled) return;
    if (file && !acceptsFile(file, formats)) {
      setFormatRejected(true);
      return;
    }
    setFormatRejected(false);
    onFileChange(file);
  };

  const handleChange = (event: ChangeEvent<HTMLInputElement>) => {
    const input = event.currentTarget;
    const file = input.files?.[0] ?? null;
    // Clear the picker so the same path can be selected after a drop.
    input.value = "";
    selectFile(file);
  };

  const handleDragOver = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    if (!disabled) setDragging(true);
  };

  const handleDragLeave = () => {
    setDragging(false);
  };

  const handleDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setDragging(false);
    const file = event.dataTransfer.files[0];
    if (file) selectFile(file);
  };

  const describedBy = [selectionId, hintId, formatRejected && errorId].filter(Boolean).join(" ");

  return (
    <div className={["ui-file-dropzone", className].filter(Boolean).join(" ")}>
      <label className="ui-file-dropzone__label" htmlFor={fieldId}>
        {label}
      </label>
      <div
        className={[
          "ui-file-dropzone__surface",
          dragging ? "is-dragging" : "",
          disabled ? "is-disabled" : "",
        ]
          .filter(Boolean)
          .join(" ")}
        onDragLeave={handleDragLeave}
        onDragOver={handleDragOver}
        onDrop={handleDrop}
      >
        <input
          accept={accept}
          aria-describedby={describedBy}
          aria-label={ariaLabel ?? label}
          className="ui-file-dropzone__input"
          disabled={disabled}
          id={fieldId}
          key={inputKey}
          onChange={handleChange}
          type="file"
        />
        <div className="ui-file-dropzone__info">
          <span aria-hidden="true" className="ui-file-dropzone__icon">
            <SolarIcon name="fileDownload" size={18} />
          </span>
          <div className="ui-file-dropzone__copy">
            <span aria-live="polite" className="ui-file-dropzone__primary" id={selectionId}>
              {fileName || placeholder}
            </span>
            <span className="ui-file-dropzone__hint" id={hintId}>{hint}</span>
          </div>
        </div>
        <span aria-hidden="true" className="ui-file-dropzone__trigger">
          {fileName ? "更换文件" : triggerLabel}
        </span>
      </div>
      {formatRejected ? (
        <p className="ui-field__error" id={errorId} role="alert">
          文件格式不支持。请选择 {formats.join("、")} 文件。
        </p>
      ) : null}
    </div>
  );
}
