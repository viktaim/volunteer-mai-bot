export default function Icon( {icon, size = 24}: {icon: string, size?: number}) {
    return (
        <img
            src={icon}
            alt=""
            width={size}
            height={size}
            className="block"
        />
    )
}