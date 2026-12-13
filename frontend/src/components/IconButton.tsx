type IconButtonProps = {
  icon: string;
  onClick?: () => void;
  ariaLabel?: string;
};

export default function IconButton({ icon, onClick, ariaLabel }: IconButtonProps) {
  return (
    <button
      type="button"
      aria-label={ariaLabel}
      className="cursor-pointer"
      onClick={onClick}
    >
      <img src={icon} alt="" className="h-7 w-7" />
    </button>
  );
}
