
import Image from "next/image";

type BrandVariant = "full" | "icon";
type BrandSize = "sm" | "md" | "lg";

type CaaSBrandProps = {
  variant?: BrandVariant;
  size?: BrandSize;
  priority?: boolean;
  decorative?: boolean;
  className?: string;
};

const BRAND_ASSETS = {
  full: "/branding/caas-logo.png",
  icon: "/branding/caas-icon.png",
} as const;

const BRAND_DIMENSIONS = {
  full: {
    sm: { width: 136, height: 94 },
    md: { width: 182, height: 125 },
    lg: { width: 220, height: 151 },
  },
  icon: {
    sm: { width: 32, height: 32 },
    md: { width: 44, height: 44 },
    lg: { width: 64, height: 64 },
  },
} as const;

export default function CaaSBrand({
  variant = "full",
  size = "md",
  priority = false,
  decorative = false,
  className = "",
}: CaaSBrandProps) {
  const { width, height } = BRAND_DIMENSIONS[variant][size];

  return (
    <span
      className={`inline-flex shrink-0 items-center justify-center overflow-hidden rounded-lg bg-black ${className}`}
      style={{ width, height }}
      aria-hidden={decorative ? true : undefined}
    >
      <Image
        src={BRAND_ASSETS[variant]}
        alt={
          decorative
            ? ""
            : variant === "full"
              ? "CaaS — Clustering as a Service"
              : "CaaS"
        }
        width={width}
        height={height}
        priority={priority}
        sizes={`${width}px`}
        className="block h-full w-full object-contain"
      />
    </span>
  );
}
