import {
  Select,
  SelectContent,
  SelectIcon,
  SelectItem,
  SelectItemIndicator,
  SelectItemText,
  SelectTrigger,
  SelectValue,
} from '@langgenius/dify-ui/select'

type PolicySelectProps<T extends string> = {
  label: string
  options: Partial<Record<T, string>>
  value: T | null
  onChange: (value: T) => void
  disabled?: boolean
}

export function PolicySelect<T extends string>({
  label,
  options,
  value,
  disabled,
  onChange,
}: PolicySelectProps<T>) {
  return (
    <Select
      value={value}
      onValueChange={(next: T | null) => {
        if (next) onChange(next)
      }}
    >
      <SelectTrigger size="sm" className="w-full" aria-label={label} disabled={disabled}>
        <SelectValue placeholder={label}>{value ? options[value] : null}</SelectValue>
        <SelectIcon />
      </SelectTrigger>
      <SelectContent>
        {(Object.keys(options) as T[]).map((key) => (
          <SelectItem key={key} value={key}>
            <SelectItemText>{options[key]}</SelectItemText>
            <SelectItemIndicator />
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}
