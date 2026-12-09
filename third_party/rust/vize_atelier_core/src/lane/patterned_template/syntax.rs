use vize_l0::String;

use crate::ExpressionNode;

pub(super) fn expression_source(exp: &ExpressionNode<'_>, source: &str) -> String {
    match exp {
        ExpressionNode::Simple(simple) => simple.content.into(),
        // Read back from the source and decoded as Vue reads it (see `entity`).
        ExpressionNode::Compound(compound) => {
            crate::entity::authored_expression_text(source, compound.loc.span)
        }
    }
}
