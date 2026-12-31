pub fn normalize(input: &str) -> String {
    input.split_whitespace().collect::<Vec<_>>().join(" ")
}

#[cfg(test)]
mod tests {
    use super::normalize;

    #[test]
    fn collapses_whitespace() {
        assert_eq!(normalize("  cz   rust  "), "cz rust");
    }

    #[test]
    fn empty_input_is_empty() {
        assert_eq!(normalize("  "), "");
    }
}
