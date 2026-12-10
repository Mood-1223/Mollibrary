import type { VariantProps } from "class-variance-authority"
import { cva } from "class-variance-authority"

export { default as Button } from "./Button.vue"

export const buttonVariants = cva(
  "fx-btn relative overflow-hidden inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-lg text-sm font-medium transition-all duration-150 active:translate-y-[1px] active:scale-[0.96] disabled:pointer-events-none disabled:opacity-50 [&_svg]:pointer-events-none [&_svg:not([class*='size-'])]:size-4 shrink-0 [&_svg]:shrink-0 outline-none focus-visible:border-ring focus-visible:ring-ring/50 focus-visible:ring-3 aria-invalid:ring-destructive/20 dark:aria-invalid:ring-destructive/40 aria-invalid:border-destructive",
  {
    variants: {
      variant: {
        default:
          "fx-btn-sheen acg-btn-glow bg-gradient-to-b from-primary to-primary/90 text-primary-foreground shadow-[inset_0_1px_0_rgba(255,255,255,0.22),0_2px_8px_-2px_color-mix(in_srgb,var(--primary)_45%,transparent)] hover:-translate-y-[1px] hover:brightness-105 hover:shadow-[inset_0_1px_0_rgba(255,255,255,0.28),0_6px_16px_-4px_color-mix(in_srgb,var(--primary)_55%,transparent)] active:shadow-[inset_0_2px_6px_rgba(0,0,0,0.22)]",
        destructive:
          "fx-btn-sheen bg-destructive text-white shadow-xs hover:-translate-y-[1px] hover:bg-destructive/90 focus-visible:ring-destructive/20 dark:focus-visible:ring-destructive/40 dark:bg-destructive/75",
        outline:
          "fx-btn-sheen border border-line/85 bg-panel/75 backdrop-blur-sm shadow-2xs hover:-translate-y-[1px] hover:border-pine/50 hover:bg-accent/70 hover:text-accent-foreground dark:bg-panel/45 dark:hover:bg-accent/55",
        secondary:
          "bg-secondary/90 text-secondary-foreground hover:bg-secondary",
        ghost:
          "hover:bg-accent/75 hover:text-accent-foreground dark:hover:bg-accent/50",
        link: "overflow-visible text-primary underline-offset-4 hover:underline active:translate-y-0 active:scale-100",
      },
      size: {
        "default": "h-9 px-4 py-2 has-[>svg]:px-3",
        "xs": "h-6 gap-1 rounded-md px-2 text-xs has-[>svg]:px-1.5 [&_svg:not([class*='size-'])]:size-3",
        "sm": "h-8 rounded-lg gap-1.5 px-3 has-[>svg]:px-2.5",
        "lg": "h-10 rounded-lg px-6 has-[>svg]:px-4",
        "icon": "size-9",
        "icon-xs": "size-6 rounded-md [&_svg:not([class*='size-'])]:size-3",
        "icon-sm": "size-8 rounded-lg",
        "icon-lg": "size-10 rounded-lg",
      },
    },
    defaultVariants: {
      variant: "default",
      size: "default",
    },
  },
)
export type ButtonVariants = VariantProps<typeof buttonVariants>
