import { useEffect, useId, useMemo, useRef, useState } from "react";
import type { SelectOption } from "../types/dashboard";
import { SolarIcon } from "./SolarIcon";
import "./SearchableStoreSelect.css";

interface SearchableStoreSelectProps {
  allowEmpty?: boolean;
  disabled?: boolean;
  emptyLabel?: string;
  emptyMessage?: string;
  loading?: boolean;
  onChange: (value: string) => void;
  onOpen?: () => void;
  onSearch?: (query: string) => void;
  /** Server search also matches historical names and identifiers absent from the label. */
  serverFiltered?: boolean;
  options: SelectOption[];
  placeholder?: string;
  value: string;
}

function normalize(value: string): string {
  return value.trim().toLowerCase();
}

function optionText(option: SelectOption): string {
  return option.label;
}

function displayValue(options: SelectOption[], value: string): string {
  return options.find((option) => option.value === value)?.label ?? "";
}

export function SearchableStoreSelect({
  allowEmpty = false,
  disabled = false,
  emptyLabel = "全部",
  emptyMessage = "未找到门店",
  loading = false,
  onChange,
  onOpen,
  onSearch,
  serverFiltered = false,
  options,
  placeholder = "输入门店名称",
  value,
}: SearchableStoreSelectProps) {
  const inputId = useId();
  const [inputValue, setInputValue] = useState(() =>
    displayValue(options, value),
  );
  const [isOpen, setIsOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState(-1);
  const blurTimer = useRef<number | null>(null);

  const cancelPendingBlur = () => {
    if (blurTimer.current !== null) {
      window.clearTimeout(blurTimer.current);
      blurTimer.current = null;
    }
  };

  useEffect(() => () => {
    if (blurTimer.current !== null) window.clearTimeout(blurTimer.current);
  }, []);

  const allOptions = useMemo(() => {
    const unique = new Map<string, SelectOption>();
    if (allowEmpty) {
      unique.set("", { value: "", label: emptyLabel });
    }
    options.forEach((option) => {
      if (!unique.has(option.value)) {
        unique.set(option.value, option);
      }
    });
    return [...unique.values()];
  }, [allowEmpty, emptyLabel, options]);

  useEffect(() => {
    if (!isOpen) {
      setInputValue(displayValue(allOptions, value));
    }
  }, [allOptions, isOpen, value]);

  // Restore a pinned selection after searching for a different store and closing the menu.
  useEffect(() => {
    if (serverFiltered && !isOpen && value) onSearch?.("");
  }, [isOpen, onSearch, serverFiltered, value]);

  const filteredOptions = useMemo(() => {
    const query = normalize(inputValue);
    if (serverFiltered) {
      if (loading) return [];
      return query ? allOptions.filter((option) => option.value !== "") : allOptions;
    }
    if (!query) {
      return allOptions;
    }
    return allOptions
      .filter((option) => normalize(optionText(option)).includes(query));
  }, [allOptions, inputValue, loading, serverFiltered]);

  const selectOption = (option: SelectOption) => {
    cancelPendingBlur();
    onChange(option.value);
    setInputValue(option.label);
    setIsOpen(false);
    setActiveIndex(-1);
  };

  return (
    <div className="searchable-store-select">
      <input
        aria-activedescendant={
          isOpen && filteredOptions[activeIndex]
            ? `${inputId}-option-${activeIndex}`
            : undefined
        }
        aria-autocomplete="list"
        aria-controls={`${inputId}-menu`}
        aria-expanded={isOpen}
        autoComplete="off"
        disabled={disabled}
        placeholder={placeholder}
        role="combobox"
        value={inputValue}
        onBlur={() => {
          cancelPendingBlur();
          blurTimer.current = window.setTimeout(() => {
            blurTimer.current = null;
            // Closing restores the current selection through the effect above,
            // without a delayed callback capturing old options or value.
            setIsOpen(false);
          }, 120);
        }}
        onChange={(event) => {
          cancelPendingBlur();
          const nextValue = event.target.value;
          setInputValue(nextValue);
          onSearch?.(nextValue);
          setIsOpen(true);
          setActiveIndex(-1);
        }}
        onFocus={() => {
          cancelPendingBlur();
          setInputValue("");
          onOpen?.();
          onSearch?.("");
          setIsOpen(true);
          setActiveIndex(-1);
        }}
        onKeyDown={(event) => {
          if (event.key === "ArrowDown") {
            event.preventDefault();
            setIsOpen(true);
            setActiveIndex((current) => {
              if (!filteredOptions.length) {
                return -1;
              }
              return Math.min(current + 1, filteredOptions.length - 1);
            });
          }
          if (event.key === "ArrowUp") {
            event.preventDefault();
            setActiveIndex((current) => Math.max(0, current - 1));
          }
          if (event.key === "Enter" && isOpen && filteredOptions[activeIndex]) {
            event.preventDefault();
            selectOption(filteredOptions[activeIndex]);
          }
          if (event.key === "Escape") {
            setIsOpen(false);
            setActiveIndex(-1);
            setInputValue(displayValue(allOptions, value));
          }
        }}
      />
      <SolarIcon
        className="searchable-store-select__indicator"
        name="chevronDown"
        size={18}
      />
      {isOpen ? (
        <div
          className="searchable-store-select__menu"
          id={`${inputId}-menu`}
          role="listbox"
        >
          {loading ? (
            <div className="searchable-store-select__empty">正在加载...</div>
          ) : filteredOptions.length > 0 ? (
            filteredOptions.map((option, index) => (
              <div
                aria-selected={option.value === value}
                className={[
                  "searchable-store-select__option",
                  index === activeIndex ? "is-active" : "",
                ]
                  .filter(Boolean)
                  .join(" ")}
                id={`${inputId}-option-${index}`}
                key={option.value || "__empty"}
                role="option"
                onMouseDown={(event) => {
                  event.preventDefault();
                  selectOption(option);
                }}
              >
                <strong>{option.label}</strong>
                {option.value === value ? <SolarIcon name="check" size={16} /> : null}
              </div>
            ))
          ) : (
            <div className="searchable-store-select__empty">{emptyMessage}</div>
          )}
        </div>
      ) : null}
    </div>
  );
}
